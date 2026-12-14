"""GA4 MCP (run_report) → Google Ads-кампанії та конверсії за UTM."""
import datetime as dt
import json

import pandas as pd

from src import normalize
from src.ingest import ga4


def _resp(dims, metrics, rows):
    return {"dimension_headers": [{"name": d} for d in dims],
            "metric_headers": [{"name": m, "type_": "TYPE_FLOAT"} for m in metrics],
            "rows": [{"dimension_values": [{"value": v} for v in r[:len(dims)]],
                      "metric_values": [{"value": str(v)} for v in r[len(dims):]]} for r in rows]}


def _write(tmp_path, monkeypatch, name, data):
    monkeypatch.setattr(ga4, "ROOT", tmp_path)
    (tmp_path / "raw" / "ga4").mkdir(parents=True, exist_ok=True)
    (tmp_path / "raw" / "ga4" / name).write_text(json.dumps(data))


def test_google_ads_from_two_reports_merged(tmp_path, monkeypatch):
    dims = ["date", "sessionGoogleAdsCampaignId", "sessionGoogleAdsCampaignName"]
    cost = _resp(dims, ["advertiserAdCost", "advertiserAdImpressions", "advertiserAdClicks"],
                 [["20261213", "111", "Search Brand", 120.5, 3000, 150],
                  ["20261213", "(not set)", "(not set)", 0, 0, 0]])
    conv = _resp(dims, ["keyEvents", "ecommercePurchases", "purchaseRevenue"],
                 [["20261213", "111", "Search Brand", 20, 8, 640.0]])
    _write(tmp_path, monkeypatch, "123456789_ads.json", [cost, conv])
    df = ga4.google_ads("123456789", "orders")
    assert len(df) == 1
    r = df.iloc[0]
    assert (r["date"], r["campaign_id"], r["spend"], r["clicks"]) == ("2026-12-13", "111", 120.5, 150)
    assert (r["platform_conv"], r["platform_value"]) == (8, 640.0)  # basis orders → ecommercePurchases
    assert ga4.google_ads("123456789", "leads").iloc[0]["platform_conv"] == 20  # leads → keyEvents


def test_utm_events_paid_only_and_weighted_join(tmp_path, monkeypatch):
    dims = ["date", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionDefaultChannelGroup"]
    utm = _resp(dims, ["keyEvents", "ecommercePurchases", "purchaseRevenue"], [
        ["20261213", "facebook", "paid", "Prospecting UA", "Paid Social", 30, 12, 480.0],
        ["20261213", "m.facebook.com", "paid", "(not set)", "Paid Social", 5, 3, 90.0],
        ["20261213", "google", "organic", "(organic)", "Organic Search", 50, 20, 800.0],
    ])
    _write(tmp_path, monkeypatch, "123456789_utm.json", utm)
    orders, leads = ga4.utm_events("123456789")
    assert orders["n"].sum() == 35 and leads["n"].sum() == 85
    assert set(orders.loc[orders["utm_source"] == "", "n"]) == {20}  # органіка → без UTM

    ads = pd.DataFrame([{"date": "2026-12-13", "platform": "meta", "campaign_id": "120001",
                         "campaign_name": "Prospecting UA", "status": "ACTIVE", "spend": 100.0,
                         "impressions": 50000, "clicks": 900, "platform_conv": 14.0, "platform_value": 500.0}])
    monkeypatch.setattr(normalize.meta, "load", lambda *a: ads)
    monkeypatch.setattr(normalize.google_ads, "load", lambda *a: ads.iloc[0:0])
    client = {"id": "x", "source": "meta_mcp", "currency": "USD", "ga4_property_id": "123456789", "crm": {"type": "ga4"},
              "kpi": {"basis": "orders", "data": "crm"}}
    fact, att = normalize.build_fact(client, dt.date(2026, 12, 13), dt.date(2026, 12, 13))
    assert fact.iloc[0]["crm_orders"] == 12 and fact.iloc[0]["crm_revenue"] == 480.0
    a = att.iloc[0]
    assert a["paid_orders"] == 15 and abs(a["unattr_orders"] - 3 / 15) < 1e-9


def test_synthetic_dump_is_flagged(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("synth", ga4.ROOT / "scripts" / "synthetic_ga4_dump.py")
    synth = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(synth)
    synth.main(["--property", "123456789", "--since", "2026-12-01", "--until", "2026-12-13",
                "--out", str(tmp_path / "raw" / "ga4")])
    monkeypatch.setattr(ga4, "ROOT", tmp_path)
    ga4.SYNTHETIC.clear()
    ads = ga4.google_ads("123456789", "orders")
    orders, _ = ga4.utm_events("123456789")
    assert ga4.SYNTHETIC == {"123456789"}
    assert ads["campaign_name"].nunique() == 3 and ads["spend"].gt(0).all()
    assert set(orders.loc[orders["utm_source"] != "", "utm_source"]) == {"google"}  # органіка/direct — не платні


# ---------- GA4 Data API ----------
def _api_page(dims, metrics, rows, row_count):
    return {"dimensionHeaders": [{"name": d} for d in dims],
            "metricHeaders": [{"name": m, "type": "TYPE_FLOAT"} for m in metrics],
            "rows": [{"dimensionValues": [{"value": v} for v in r[:len(dims)]],
                      "metricValues": [{"value": str(v)} for v in r[len(dims):]]} for r in rows],
            "rowCount": row_count, "kind": "analyticsData#runReport"}


class _Resp:
    def __init__(self, data, status=200):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


def _fake_api(monkeypatch, tmp_path, pages_by_metric):
    """pages_by_metric: перша метрика запиту → список сторінок; записує всі тіла запитів."""
    import requests
    calls = []

    def post(url, json=None, headers=None, timeout=None):  # noqa: A002
        calls.append({"url": url, "body": json, "auth": headers["Authorization"]})
        pages = pages_by_metric[json["metrics"][0]["name"]]
        return _Resp(pages[json["offset"] // ga4.PAGE])

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(ga4, "_token", lambda: "tok")
    monkeypatch.setattr(ga4, "ROOT", tmp_path)
    ga4.SYNTHETIC.clear()
    return calls


def test_api_google_ads_two_reports_with_pagination(tmp_path, monkeypatch):
    monkeypatch.setattr(ga4, "PAGE", 2)
    dims = ga4.ADS_DIMS
    cost = ["advertiserAdCost", "advertiserAdImpressions", "advertiserAdClicks"]
    conv = ["keyEvents", "ecommercePurchases", "purchaseRevenue"]
    pages = {
        "advertiserAdCost": [
            _api_page(dims, cost, [["20261212", "111", "Search Brand", 100, 2000, 90],
                                   ["20261213", "111", "Search Brand", 120.5, 3000, 150]], 3),
            _api_page(dims, cost, [["20261213", "222", "PMax", 300, 9000, 200]], 3)],
        "keyEvents": [_api_page(dims, conv, [["20261213", "111", "Search Brand", 20, 8, 640.0]], 1)],
    }
    calls = _fake_api(monkeypatch, tmp_path, pages)
    df = ga4.google_ads("properties/123456789", "orders", dt.date(2026, 12, 1), dt.date(2026, 12, 13), "api")

    assert len(calls) == 3 and all(c["auth"] == "Bearer tok" for c in calls)
    assert calls[0]["url"].endswith("/properties/123456789:runReport")
    assert calls[0]["body"]["dateRanges"] == [{"startDate": "2026-12-01", "endDate": "2026-12-13"}]
    assert [c["body"]["offset"] for c in calls] == [0, 2, 0]
    assert len(df) == 3 and df["spend"].sum() == 520.5
    r = df[(df["campaign_id"] == "111") & (df["date"] == "2026-12-13")].iloc[0]
    assert (r["spend"], r["clicks"], r["platform_conv"], r["platform_value"]) == (120.5, 150, 8, 640.0)
    # кеш у форматі дампу: офлайн-режим читає те саме
    cached = ga4.load_dump("123456789", "ads")
    assert cached["advertiserAdCost"].sum() == 520.5 and not ga4.SYNTHETIC


def test_api_utm_feeds_crm_join(tmp_path, monkeypatch):
    dims = ga4.UTM_DIMS
    pages = {"keyEvents": [_api_page(dims, ga4.UTM_METRICS, [
        ["20261213", "facebook", "paid", "Prospecting UA", "Paid Social", 30, 12, 480.0],
        ["20261213", "google", "organic", "(organic)", "Organic Search", 50, 20, 800.0]], 2)]}
    _fake_api(monkeypatch, tmp_path, pages)
    monkeypatch.setenv("GA4_SERVICE_ACCOUNT_JSON", "{}")  # ga4_source не задано → api
    from src.ingest import crm
    client = {"id": "x", "source": "meta_api", "ga4_property_id": "123456789", "crm": {"type": "ga4"}}
    orders, leads = crm.load(client, dt.date(2026, 12, 1), dt.date(2026, 12, 13))
    assert orders["n"].sum() == 32 and leads["n"].sum() == 80
    assert set(orders["utm_campaign"]) == {"Prospecting UA", ""}


def test_api_error_falls_back_to_dump(tmp_path, monkeypatch, capsys):
    import requests
    monkeypatch.setattr(ga4, "_token", lambda: "tok")
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp({"error": {"message": "User does not have sufficient permissions"}}, 403))
    dims = ["date", "sessionGoogleAdsCampaignId", "sessionGoogleAdsCampaignName"]
    _write(tmp_path, monkeypatch, "123456789_ads.json",
           _resp(dims, ["advertiserAdCost"], [["20261213", "111", "Search Brand", 50]]))
    df = ga4.google_ads("123456789", "orders", dt.date(2026, 12, 1), dt.date(2026, 12, 13), "api")
    assert df["spend"].sum() == 50
    assert "GA4 API 403: User does not have sufficient permissions" in capsys.readouterr().err


def test_source_selection(monkeypatch):
    monkeypatch.delenv("GA4_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    assert ga4.source(None) == "mcp" and ga4.source("api") == "api"
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/x.json")
    assert ga4.source(None) == "api" and ga4.source("mcp") == "mcp"


def test_token_from_workload_identity_file(tmp_path, monkeypatch):
    """Файл, який кладе google-github-actions/auth (external_account + імперсонація сервісного акаунта)."""
    import google.auth.identity_pool as ip
    cfg = {
        "type": "external_account",
        "audience": "//iam.googleapis.com/projects/1/locations/global/workloadIdentityPools/github/providers/repo",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
                                             "ga4-reader@p.iam.gserviceaccount.com:generateAccessToken",
        "credential_source": {"url": "https://example.invalid/token?audience=x",
                              "headers": {"Authorization": "Bearer gh"},
                              "format": {"type": "json", "subject_token_field_name": "value"}},
    }
    path = tmp_path / "gha-creds-test.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.delenv("GA4_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(path))
    seen = {}

    def refresh(self, request):
        seen.update(cls=type(self), scopes=self._scopes, imp=self.service_account_email)
        self.token = "wif-token"

    monkeypatch.setattr(ip.Credentials, "refresh", refresh)
    assert ga4.source(None) == "api"
    assert ga4._token() == "wif-token"
    assert seen["cls"] is ip.Credentials and seen["scopes"] == [ga4.SCOPE]
    assert seen["imp"] == "ga4-reader@p.iam.gserviceaccount.com"
