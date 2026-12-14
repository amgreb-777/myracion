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

Звідки брати звіти — поле `ga4_source` клієнта:

  api  — напряму GA4 Data API (runReport), без Claude і MCP: для cron. Облікові дані —
         GA4_SERVICE_ACCOUNT_JSON (вміст JSON-ключа сервісного акаунта) або Application Default
         Credentials (GOOGLE_APPLICATION_CREDENTIALS / `gcloud auth application-default login`).
         Сервісний акаунт треба додати в GA4: Admin → Property access management → Viewer.
         Відповіді кешуються в ті самі raw/ga4/*.json, тож формат однаковий з MCP-дампами.
  mcp  — дампи GA4 MCP, які зберігає /daily-report у Claude Code.
  (не задано) — api, якщо задані облікові дані; інакше mcp. Якщо API падає, а дамп є — береться дамп.

Тільки агреговані дані: GA4 не віддає персональних даних користувачів.
"""
from __future__ import annotations

import datetime as dt
import json
import os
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
    return _combine(responses)


def _combine(responses: list[dict]) -> pd.DataFrame:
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


# ---------- GA4 Data API ----------
API_URL = "https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport"
SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
PAGE = 100_000
# Звіти, які робимо через API. Вартість (advertiserAd*) і конверсії — окремими запитами:
# GA4 може відмовити змішувати їх в одному звіті, а _combine зливає рядки за спільними вимірами.
API_REPORTS = {
    "ads": [(ADS_DIMS, ["advertiserAdCost", "advertiserAdImpressions", "advertiserAdClicks"]),
            (ADS_DIMS, ["keyEvents", "ecommercePurchases", "purchaseRevenue"])],
    "utm": [(UTM_DIMS, UTM_METRICS)],
}


def _prop(property_id) -> str:
    return str(property_id).replace("properties/", "")


def has_api_credentials() -> bool:
    return bool(os.environ.get("GA4_SERVICE_ACCOUNT_JSON") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"))


def source(cfg: str | None) -> str:
    if cfg in ("api", "mcp"):
        return cfg
    return "api" if has_api_credentials() else "mcp"


def _token() -> str:
    import google.auth
    import google.auth.transport.requests
    from google.oauth2 import service_account
    info = os.environ.get("GA4_SERVICE_ACCOUNT_JSON")
    if info:
        creds = service_account.Credentials.from_service_account_info(json.loads(info), scopes=[SCOPE])
    else:
        creds, _ = google.auth.default(scopes=[SCOPE])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def run_report(property_id, dims: list[str], metrics: list[str], since: dt.date, until: dt.date,
               token: str | None = None) -> list[dict]:
    """runReport з пагінацією; повертає список відповідей (сторінок) у форматі API (camelCase)."""
    import requests
    token = token or _token()
    pages, offset = [], 0
    while True:
        body = {"dateRanges": [{"startDate": str(since), "endDate": str(until)}],
                "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in metrics],
                "limit": PAGE, "offset": offset}
        r = requests.post(API_URL.format(prop=_prop(property_id)), json=body, timeout=120,
                          headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            try:
                msg = r.json().get("error", {}).get("message", r.text)
            except ValueError:
                msg = r.text
            raise RuntimeError(f"GA4 API {r.status_code}: {msg[:300]}")
        page = r.json()
        pages.append(page)
        offset += len(page.get("rows") or [])
        if not page.get("rows") or offset >= int(page.get("rowCount", 0)):
            return pages


def fetch_api(property_id, kind: str, since: dt.date, until: dt.date) -> list[dict]:
    """Усі звіти для kind ("ads" або "utm") + кеш у raw/ga4/{property}_{kind}.json."""
    token = _token()
    responses = []
    for dims, metrics in API_REPORTS[kind]:
        responses += run_report(property_id, dims, metrics, since, until, token=token)
    for r in responses:
        r["_source"] = "ga4_api"
    path = ROOT / "raw" / "ga4" / f"{_prop(property_id)}_{kind}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(responses, ensure_ascii=False), encoding="utf-8")
    rows = sum(len(r.get("rows") or []) for r in responses)
    print(f"[ga4] API {kind}: {rows} рядків за {since}…{until} → {path.relative_to(ROOT)}", file=sys.stderr)
    return responses


def load(property_id, kind: str, since: dt.date | None = None, until: dt.date | None = None,
         src: str | None = None) -> pd.DataFrame:
    """Звіт kind з API або з дампу MCP (див. docstring модуля)."""
    if source(src) == "api" and since and until:
        try:
            return _combine(fetch_api(property_id, kind, since, until))
        except Exception as e:  # noqa: BLE001 — немає доступу, мережі, бібліотеки: пробуємо дамп
            print(f"[ga4] API {kind} не вдалося ({e}) — пробую дамп MCP", file=sys.stderr)
    return load_dump(property_id, kind)


def google_ads(property_id: str, basis: str = "orders", since: dt.date | None = None,
               until: dt.date | None = None, src: str | None = None) -> pd.DataFrame:
    """Google Ads-кампанії з GA4 у форматі src/ingest/google_ads.COLS."""
    from src.ingest.google_ads import COLS
    df = load(property_id, "ads", since, until, src)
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


def utm_events(property_id: str, since: dt.date | None = None, until: dt.date | None = None,
               src: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Замовлення та ліди з GA4 за UTM у форматі CRM (агреговано: колонка n — кількість подій).
    Непланий трафік отримує порожній utm_source — так само, як органіка в CRM."""
    df = load(property_id, "utm", since, until, src)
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
