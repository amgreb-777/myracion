"""CRM (структура як у KeyCRM): замовлення та ліди з UTM.

  synthetic   — data/synthetic/crm_orders.csv, crm_leads.csv
  crm.type: keycrm + KEYCRM_API_KEY — REST https://openapi.keycrm.app/v1 (order, pipelines/cards)
  crm.type: csv + crm.orders / crm.leads — шляхи до вивантажень
Якщо CRM не налаштована — повертає порожні таблиці (KPI тоді рахуються з даних платформи).
Імена й телефони не читаємо взагалі: лише id, дата, статус, сума, UTM.
"""
from __future__ import annotations

import datetime as dt
import os

import pandas as pd
import requests

from src.config import ROOT

COLS = ["id", "created_at", "status", "total", "source", "utm_source", "utm_medium", "utm_campaign", "utm_content"]
KEYCRM = "https://openapi.keycrm.app/v1"


def _keycrm(path: str, since: dt.date, until: dt.date, key: str) -> list[dict]:
    out, page = [], 1
    while True:
        r = requests.get(f"{KEYCRM}/{path}", headers={"Authorization": f"Bearer {key}"}, params={
            "limit": 50, "page": page, "include": "marketing",
            "filter[created_between]": f"{since} 00:00:00, {until} 23:59:59"}, timeout=60)
        r.raise_for_status()
        j = r.json()
        for o in j.get("data", []):
            m = o.get("marketing") or {}
            out.append({"id": o["id"], "created_at": o["created_at"],
                        "status": "canceled" if "cancel" in str(o.get("status_group_id", "")).lower() else "completed",
                        "total": o.get("grand_total", 0), "source": o.get("source_id"),
                        "utm_source": m.get("utm_source", ""), "utm_medium": m.get("utm_medium", ""),
                        "utm_campaign": m.get("utm_campaign", ""), "utm_content": m.get("utm_content", "")})
        if not j.get("next_page_url"):
            return out
        page += 1


def load(client: dict, since: dt.date, until: dt.date) -> tuple[pd.DataFrame, pd.DataFrame]:
    crm = client.get("crm") or {}
    if client.get("source", "synthetic") == "synthetic":
        o = pd.read_csv(ROOT / "data" / "synthetic" / "crm_orders.csv", dtype=str, keep_default_na=False)
        l = pd.read_csv(ROOT / "data" / "synthetic" / "crm_leads.csv", dtype=str, keep_default_na=False)
        o, l = o[o["client"] == client["id"]], l[l["client"] == client["id"]]
    elif crm.get("type") == "keycrm" and os.environ.get(crm.get("api_key_env", "KEYCRM_API_KEY")):
        key = os.environ[crm.get("api_key_env", "KEYCRM_API_KEY")]
        o = pd.DataFrame(_keycrm("order", since, until, key))
        l = pd.DataFrame(_keycrm("pipelines/cards", since, until, key))
    elif crm.get("type") == "ga4" and client.get("ga4_property_id"):
        # GA4 замість CRM: агреговані конверсії за UTM, колонка n — кількість подій у рядку
        from src.ingest import ga4
        o, l = ga4.utm_events(client["ga4_property_id"], since, until, client.get("ga4_source"))
        o = o[(o["date"] >= str(since)) & (o["date"] <= str(until))].copy()
        l = l[(l["date"] >= str(since)) & (l["date"] <= str(until))].copy()
        return o, l
    elif crm.get("type") == "csv":
        o = pd.read_csv(ROOT / crm["orders"], dtype=str, keep_default_na=False) if crm.get("orders") else pd.DataFrame()
        l = pd.read_csv(ROOT / crm["leads"], dtype=str, keep_default_na=False) if crm.get("leads") else pd.DataFrame()
    else:
        return pd.DataFrame(columns=COLS), pd.DataFrame(columns=COLS)
    for df in (o, l):
        for c in COLS:
            if c not in df.columns:
                df[c] = ""
        df["date"] = df["created_at"].astype(str).str[:10]
    o = o[(o["date"] >= str(since)) & (o["date"] <= str(until))].copy()
    l = l[(l["date"] >= str(since)) & (l["date"] <= str(until))].copy()
    o["total"] = pd.to_numeric(o["total"], errors="coerce").fillna(0.0)
    return o, l
