"""GA4 (Google Analytics MCP, інструмент run_report) як джерело даних.

Два дампи на property, обидва — відповіді run_report як є (dict або список dict'ів):

  raw/ga4/{property}_ads.json — Google Ads через зв'язку GA4 ↔ Google Ads:
      dimensions: date, sessionGoogleAdsCampaignId, sessionGoogleAdsCampaignName
      metrics:    advertiserAdCost, advertiserAdImpressions, advertiserAdClicks,
                  keyEvents, ecommercePurchases, purchaseRevenue
      Якщо GA4 відмовить через несумісність метрик — зробіть два звіти (вартість окремо,
      keyEvents/ecommercePurchases/purchaseRevenue окремо) і покладіть обидва у файл списком:
      рядки зіллються за спільними вимірами.

  raw/ga4/{property}_utm.json — конверсії за UTM (замість CRM, `crm: {type: ga4}`):
      dimensions: date, sessionSource, sessionMedium, sessionCampaignName, sessionDefaultChannelGroup
      metrics:    keyEvents, ecommercePurchases, purchaseRevenue

Тільки агреговані дані: GA4 не віддає персональних даних користувачів.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

from src.config import ROOT

ADS_DIMS = ["date", "sessionGoogleAdsCampaignId", "sessionGoogleAdsCampaignName"]
ADS_METRICS = ["advertiserAdCost", "advertiserAdImpressions", "advertiserAdClicks",
               "keyEvents", "ecommercePurchases", "purchaseRevenue"]
UTM_DIMS = ["date", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionDefaultChannelGroup"]
UTM_METRICS = ["keyEvents", "ecommercePurchases", "purchaseRevenue"]

# канали GA4, які вважаємо платним трафіком (решта — organic/direct/referral → «без UTM»)
PAID_GROUPS = {"paid search", "paid social", "paid shopping", "paid video", "paid other", "display",
               "cross-network", "audio", "sms"}
PAID_MEDIUMS = {"cpc", "ppc", "cpm", "paid", "paidsocial", "paid_social", "paid-social", "cpa", "display", "social_paid"}
NOT_SET = {"(not set)", "(none)", "(direct)", "(organic)", "(referral)", "(not provided)", ""}

# property, для яких підхоплено синтетичний дамп (scripts/synthetic_ga4_dump.py) — run.py
# виводить про це попередження у звіті. Скидається на початку кожного клієнта.
SYNTHETIC: set[str] = set()


def _responses(path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        if isinstance(d, dict) and "result" in d and "rows" not in d:  # обгортка деяких клієнтів MCP
            d = d["result"] if isinstance(d["result"], dict) else json.loads(d["result"])
        out.append(d)
    return out


def _frame(resp: dict) -> pd.DataFrame:
    """run_report (proto → dict, snake_case або camelCase) → DataFrame."""
    dh = [h["name"] for h in resp.get("dimension_headers") or resp.get("dimensionHeaders") or []]
    mh = [h["name"] for h in resp.get("metric_headers") or resp.get("metricHeaders") or []]
    rows = []
    for r in resp.get("rows") or []:
        dv = r.get("dimension_values") or r.get("dimensionValues") or []
        mv = r.get("metric_values") or r.get("metricValues") or []
        row = {k: v.get("value", "") for k, v in zip(dh, dv)}
        row.update({k: pd.to_numeric(v.get("value", 0), errors="coerce") for k, v in zip(mh, mv)})
        rows.append(row)
    df = pd.DataFrame(rows, columns=dh + mh)
    if "date" in df.columns:  # GA4 віддає YYYYMMDD
        df["date"] = pd.to_datetime(df["date"], format="%Y%m%d").dt.strftime("%Y-%m-%d")
    return df


def _dims(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]


def load_dump(property_id: str, kind: str) -> pd.DataFrame:
    path = ROOT / "raw" / "ga4" / f"{str(property_id).replace('properties/', '')}_{kind}.json"
    if not path.exists():
        print(f"[ga4] немає {path.relative_to(ROOT)} — спершу збережіть run_report з GA4 MCP", file=sys.stderr)
        return pd.DataFrame()
    responses = _responses(path)
    if any(isinstance(r, dict) and r.get("_synthetic") for r in responses):
        SYNTHETIC.add(str(property_id).replace("properties/", ""))
        print(f"[ga4] {path.relative_to(ROOT)} — СИНТЕТИЧНІ дані, не реальний GA4", file=sys.stderr)
    frames = [f for f in (_frame(r) for r in responses) if not f.empty]
    if not frames:
        return pd.DataFrame()
    # кілька звітів (пагінація або розбиття метрик): однакові виміри → concat, різні метрики → merge
    df = frames[0]
    for f in frames[1:]:
        dims = [c for c in _dims(f) if c in df.columns]
        new_metrics = [c for c in f.columns if c not in df.columns]
        if new_metrics and dims:
            df = df.merge(f[dims + new_metrics], on=dims, how="outer")
        else:
            df = pd.concat([df, f], ignore_index=True)
    dims = _dims(df)
    return df.groupby(dims, as_index=False, dropna=False).sum(numeric_only=True)


def google_ads(property_id: str, basis: str = "orders") -> pd.DataFrame:
    """Google Ads-кампанії з GA4 у форматі src/ingest/google_ads.COLS."""
    from src.ingest.google_ads import COLS
    df = load_dump(property_id, "ads")
    if df.empty:
        return pd.DataFrame(columns=COLS)
    df = df[~df["sessionGoogleAdsCampaignName"].isin(NOT_SET)].copy()
    conv_col = "ecommercePurchases" if basis == "orders" and "ecommercePurchases" in df else "keyEvents"
    cid = df.get("sessionGoogleAdsCampaignId", pd.Series("", index=df.index)).astype(str)
    cid = cid.where(~cid.isin(NOT_SET), df["sessionGoogleAdsCampaignName"])
    out = pd.DataFrame({
        "date": df["date"], "campaign_id": cid, "campaign_name": df["sessionGoogleAdsCampaignName"],
        "status": "ACTIVE", "daily_budget": np.nan,
        "spend": df.get("advertiserAdCost", 0.0), "impressions": df.get("advertiserAdImpressions", 0),
        "clicks": df.get("advertiserAdClicks", 0), "platform_conv": df.get(conv_col, 0.0),
        "platform_value": df.get("purchaseRevenue", 0.0), "advertising_channel_type": None,
    })
    return out[COLS].fillna({"spend": 0.0, "impressions": 0, "clicks": 0, "platform_conv": 0.0, "platform_value": 0.0})


def utm_events(property_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Замовлення та ліди з GA4 за UTM у форматі CRM (агреговано: колонка n — кількість подій).
    Непланий трафік отримує порожній utm_source — так само, як органіка в CRM."""
    df = load_dump(property_id, "utm")
    cols = ["date", "utm_source", "utm_medium", "utm_campaign", "status", "total", "n"]
    if df.empty:
        return pd.DataFrame(columns=cols), pd.DataFrame(columns=cols)
    grp = df.get("sessionDefaultChannelGroup", pd.Series("", index=df.index)).str.lower()
    med = df.get("sessionMedium", pd.Series("", index=df.index)).str.lower()
    paid = grp.isin(PAID_GROUPS) | med.isin(PAID_MEDIUMS)
    src = df.get("sessionSource", pd.Series("", index=df.index)).str.lower().str.replace(r"^(m\.|l\.|lm\.)", "",
                                                                                         regex=True)
    src = src.replace({"facebook.com": "facebook", "instagram.com": "instagram", "ig": "instagram"})
    camp = df.get("sessionCampaignName", pd.Series("", index=df.index)).where(lambda s: ~s.isin(NOT_SET), "")
    base = pd.DataFrame({"date": df["date"], "utm_source": src.where(paid, ""), "utm_medium": med,
                         "utm_campaign": camp.where(paid, ""), "status": "completed"})
    orders = base.assign(n=df.get("ecommercePurchases", 0.0), total=df.get("purchaseRevenue", 0.0))
    leads = base.assign(n=df.get("keyEvents", 0.0), total=0.0)
    return orders[orders["n"] > 0][cols].reset_index(drop=True), leads[leads["n"] > 0][cols].reset_index(drop=True)
