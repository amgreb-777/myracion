"""Google Ads: GAQL до ресурсу campaign.

  synthetic            — data/synthetic/google.csv
  google_source: mcp   — дамп Google Ads MCP (search_search) у raw/google/{customer_id}.json,
                         див. scripts/extract_mcp_dump.py і README «Google Ads MCP»
  google_source: ga4   — Google Ads з GA4 (зв'язка GA4 ↔ Google Ads): GA4 Data API або дамп GA4 MCP
                         run_report у raw/ga4/{ga4_property_id}_ads.json — див. src/ingest/ga4.py
  google_source: api   — (за замовчуванням) Google Ads API REST searchStream. Потрібні змінні:
              GOOGLE_ADS_DEVELOPER_TOKEN, GOOGLE_ADS_CLIENT_ID, GOOGLE_ADS_CLIENT_SECRET,
              GOOGLE_ADS_REFRESH_TOKEN, (опц.) GOOGLE_ADS_LOGIN_CUSTOMER_ID (MCC).
              Без них повертає порожню таблицю з попередженням — звіт іде лише по Meta.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

import pandas as pd
import requests

from src.config import ROOT

API = "https://googleads.googleapis.com/v26"  # підтримувані версії: v23–v26 (грудень 2026)
COLS = ["date", "campaign_id", "campaign_name", "status", "daily_budget", "spend", "impressions",
        "clicks", "platform_conv", "platform_value", "advertising_channel_type"]

GAQL = """
SELECT segments.date, campaign.id, campaign.name, campaign.status,
       campaign.advertising_channel_type, campaign_budget.amount_micros,
       metrics.cost_micros, metrics.impressions, metrics.clicks,
       metrics.conversions, metrics.conversions_value
FROM campaign
WHERE segments.date BETWEEN '{since}' AND '{until}'
  AND campaign.status != 'REMOVED'
"""

ENV = ["GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN"]


def _access_token() -> str:
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"], "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_ADS_REFRESH_TOKEN"], "grant_type": "refresh_token"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def fetch_api(customer_id: str, since: dt.date, until: dt.date) -> pd.DataFrame:
    cid = customer_id.replace("-", "")
    cache = ROOT / "raw" / "google" / f"{cid}_{since}_{until}.json"
    if cache.exists():
        batches = json.loads(cache.read_text())
    else:
        headers = {"Authorization": f"Bearer {_access_token()}",
                   "developer-token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"]}
        if os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID"):
            headers["login-customer-id"] = os.environ["GOOGLE_ADS_LOGIN_CUSTOMER_ID"].replace("-", "")
        r = requests.post(f"{API}/customers/{cid}/googleAds:searchStream", headers=headers,
                          json={"query": GAQL.format(since=since, until=until)}, timeout=120)
        r.raise_for_status()
        batches = r.json()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(batches))
    rows = []
    for b in batches:
        for x in b.get("results", []):
            c, m, s = x["campaign"], x.get("metrics", {}), x["segments"]
            rows.append({
                "date": s["date"], "campaign_id": str(c["id"]), "campaign_name": c["name"],
                "status": "ACTIVE" if c.get("status") == "ENABLED" else c.get("status"),
                "daily_budget": int(x.get("campaignBudget", {}).get("amountMicros", 0)) / 1e6 or None,
                "spend": int(m.get("costMicros", 0)) / 1e6, "impressions": int(m.get("impressions", 0)),
                "clicks": int(m.get("clicks", 0)), "platform_conv": float(m.get("conversions", 0)),
                "platform_value": float(m.get("conversionsValue", 0)),
                "advertising_channel_type": c.get("advertisingChannelType"),
            })
    return pd.DataFrame(rows, columns=COLS)


# поля для Google Ads MCP search_search — ті самі, що в GAQL вище
MCP_FIELDS = ["segments.date", "campaign.id", "campaign.name", "campaign.status",
              "campaign.advertising_channel_type", "campaign_budget.amount_micros",
              "metrics.cost_micros", "metrics.impressions", "metrics.clicks",
              "metrics.conversions", "metrics.conversions_value"]


def load_mcp_dump(customer_id: str) -> pd.DataFrame:
    """Рядки search_search: плоскі словники {"segments.date": ..., "metrics.cost_micros": ...}."""
    cid = str(customer_id).replace("-", "")
    path = ROOT / "raw" / "google" / f"{cid}.json"
    if not path.exists():
        print(f"[google_ads] немає {path.relative_to(ROOT)} — спершу збережіть дамп Google Ads MCP",
              file=sys.stderr)
        return pd.DataFrame(columns=COLS)
    rows = []
    for x in json.loads(path.read_text(encoding="utf-8")):
        status = x.get("campaign.status")
        budget = float(x.get("campaign_budget.amount_micros") or 0) / 1e6
        rows.append({
            "date": x["segments.date"], "campaign_id": str(x["campaign.id"]), "campaign_name": x["campaign.name"],
            "status": "ACTIVE" if status == "ENABLED" else status, "daily_budget": budget or None,
            "spend": float(x.get("metrics.cost_micros") or 0) / 1e6,
            "impressions": int(x.get("metrics.impressions") or 0), "clicks": int(x.get("metrics.clicks") or 0),
            "platform_conv": float(x.get("metrics.conversions") or 0),
            "platform_value": float(x.get("metrics.conversions_value") or 0),
            "advertising_channel_type": x.get("campaign.advertising_channel_type"),
        })
    return pd.DataFrame(rows, columns=COLS)


def load(client: dict, since: dt.date, until: dt.date) -> pd.DataFrame:
    if client.get("source", "synthetic") == "synthetic":
        df = pd.read_csv(ROOT / "data" / "synthetic" / "google.csv", dtype={"campaign_id": str})
        df = df[df["client"] == client["id"]].drop(columns=["client"])
    elif client.get("google_source") == "ga4" and client.get("ga4_property_id"):
        from src.ingest import ga4
        df = ga4.google_ads(client["ga4_property_id"], (client.get("kpi") or {}).get("basis", "orders"),
                            since, until, client.get("ga4_source"))
    elif not client.get("google_customer_id"):
        return pd.DataFrame(columns=COLS + ["platform"])
    elif client.get("google_source") == "mcp":
        df = load_mcp_dump(client["google_customer_id"])
    elif not all(os.environ.get(k) for k in ENV):
        print(f"[google_ads] {client['id']}: немає {', '.join(k for k in ENV if not os.environ.get(k))} "
              f"— Google Ads пропущено", file=sys.stderr)
        return pd.DataFrame(columns=COLS + ["platform"])
    else:
        df = fetch_api(client["google_customer_id"], since, until)
    df = df[(df["date"] >= str(since)) & (df["date"] <= str(until))].copy()
    df["platform"] = "google"
    return df
