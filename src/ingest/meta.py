"""Meta Ads: insights на рівні кампанії, time_increment=1.

Три джерела (поле `source` у clients.yaml):
  synthetic — data/synthetic/meta.csv
  meta_mcp  — raw/meta/{account_id}.json, вивантажені через Meta Ads MCP у Claude Code
              (scripts/extract_mcp_dump.py)
  meta_api  — Marketing API GET /act_{id}/insights, токен META_ACCESS_TOKEN
Повертає DataFrame у форматі platform-рядків fact_daily.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib

import pandas as pd
import requests

from src.config import ROOT

GRAPH = "https://graph.facebook.com/v21.0"
COLS = ["date", "campaign_id", "campaign_name", "status", "daily_budget", "spend", "impressions",
        "clicks", "reach", "frequency", "frequency_7d", "platform_conv", "platform_value"]


def _num(v, default=0.0):
    if v is None:
        return default
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return default


def _conv(row: dict, basis: str) -> float:
    if basis == "leads":
        return _num(row.get("lead"))
    return _num(row.get("omni_purchase"))


def from_mcp_rows(rows: list[dict], basis: str) -> pd.DataFrame:
    """Рядки ads_get_ad_entities (MCP) → стандартний формат."""
    out = []
    for r in rows:
        out.append({
            "date": r["date_start"], "campaign_id": str(r["id"]), "campaign_name": r.get("name", ""),
            "status": r.get("effective_status") or "ACTIVE",
            "daily_budget": _num(r.get("daily_budget"), None),
            "spend": _num(r.get("amount_spent")), "impressions": _num(r.get("impressions")),
            "clicks": _num(r.get("link_click")), "reach": _num(r.get("reach")),
            "frequency": _num(r.get("frequency")), "frequency_7d": None,
            "platform_conv": _conv(r, basis),
            "platform_value": _num(r.get("omni_purchase_values")) if basis == "orders" else 0.0,
        })
    return pd.DataFrame(out, columns=COLS)


def load_mcp_dump(account_id: str, basis: str) -> pd.DataFrame:
    acc = account_id.replace("act_", "")
    p = ROOT / "raw" / "meta" / f"{acc}.json"
    if not p.exists():
        raise FileNotFoundError(f"{p} не знайдено: вивантажте дані через Meta Ads MCP "
                                f"і запустіть scripts/extract_mcp_dump.py")
    return from_mcp_rows(json.loads(p.read_text(encoding="utf-8")), basis)


def _action(actions: list | None, types: tuple[str, ...]) -> float:
    for a in actions or []:
        if a.get("action_type") in types:
            return _num(a.get("value"))
    return 0.0


PURCHASE = ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase")
LEAD = ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead")


def fetch_api(account_id: str, since: dt.date, until: dt.date, basis: str,
              token: str | None = None, cache_dir: pathlib.Path | None = None) -> pd.DataFrame:
    """Marketing API. Сирі відповіді кешуються в raw/, щоб перезапуск не тягнув вдруге."""
    token = token or os.environ["META_ACCESS_TOKEN"]
    acc = account_id if account_id.startswith("act_") else f"act_{account_id}"
    cache = (cache_dir or ROOT / "raw" / "meta_api") / f"{acc}_{since}_{until}.json"
    if cache.exists():
        data = json.loads(cache.read_text())
    else:
        params = {
            "access_token": token, "level": "campaign", "time_increment": 1,
            "time_range": json.dumps({"since": str(since), "until": str(until)}),
            "fields": "date_start,campaign_id,campaign_name,spend,impressions,reach,frequency,"
                      "inline_link_clicks,actions,action_values",
            "limit": 500,
        }
        data, url = [], f"{GRAPH}/{acc}/insights"
        while url:
            r = requests.get(url, params=params, timeout=60)
            r.raise_for_status()
            j = r.json()
            data += j.get("data", [])
            url, params = j.get("paging", {}).get("next"), None
        # статуси та бюджети кампаній (для правила «нульова доставка»)
        r = requests.get(f"{GRAPH}/{acc}/campaigns", params={
            "access_token": token, "fields": "id,effective_status,daily_budget", "limit": 500}, timeout=60)
        r.raise_for_status()
        camps = {c["id"]: c for c in r.json().get("data", [])}
        for row in data:
            c = camps.get(row["campaign_id"], {})
            row["effective_status"] = c.get("effective_status")
            row["daily_budget"] = _num(c.get("daily_budget"), None)
            if row["daily_budget"]:
                row["daily_budget"] /= 100  # мінімальні одиниці валюти
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data, ensure_ascii=False))
    out = [{
        "date": r["date_start"], "campaign_id": r["campaign_id"], "campaign_name": r["campaign_name"],
        "status": r.get("effective_status") or "ACTIVE", "daily_budget": r.get("daily_budget"),
        "spend": _num(r.get("spend")), "impressions": _num(r.get("impressions")),
        "clicks": _num(r.get("inline_link_clicks")), "reach": _num(r.get("reach")),
        "frequency": _num(r.get("frequency")), "frequency_7d": None,
        "platform_conv": _action(r.get("actions"), LEAD if basis == "leads" else PURCHASE),
        "platform_value": _action(r.get("action_values"), PURCHASE) if basis == "orders" else 0.0,
    } for r in data]
    return pd.DataFrame(out, columns=COLS)


def load(client: dict, since: dt.date, until: dt.date) -> pd.DataFrame:
    src, basis = client.get("source", "synthetic"), client["kpi"]["basis"]
    if src == "synthetic":
        df = pd.read_csv(ROOT / "data" / "synthetic" / "meta.csv", dtype={"campaign_id": str})
        df = df[df["client"] == client["id"]].drop(columns=["client"])
    elif src == "meta_mcp":
        df = load_mcp_dump(client["meta_account_id"], basis)
    elif src == "meta_api":
        df = fetch_api(client["meta_account_id"], since, until, basis)
    else:
        raise ValueError(f"невідоме джерело Meta: {src}")
    df = df[(df["date"] >= str(since)) & (df["date"] <= str(until))].copy()
    df["platform"] = "meta"
    return df
