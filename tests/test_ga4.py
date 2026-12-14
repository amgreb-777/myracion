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
