"""Normalize: єдина таблиця fact_daily + join реклама ↔ CRM по UTM.

Ключ join: date + platform + campaign_id (utm_campaign = ID кампанії).
Fallback для старих кампаній: нормалізована назва (нижній регістр, без пробілів і дат).
Платні замовлення без збігу з кампанією → бакет unattributed (частка рахується щодня).

Корекція атрибуції: коли частина платних замовлень втрачає utm_campaign (злам UTM),
CRM-метрики всіх кампаній клієнта масштабуються на (1 − u_base) / (1 − u_day),
де u — частка unattributed, u_base — медіана за 7 попередніх днів. Так злам UTM
не маскується під «падіння CR» у кожній кампанії, а ловиться окремим правилом.
"""
from __future__ import annotations

import datetime as dt
import re

import numpy as np
import pandas as pd

from src.ingest import crm, google_ads, meta

SOURCE_MAP = {"facebook": "meta", "fb": "meta", "instagram": "meta", "ig": "meta", "meta": "meta",
              "google": "google", "adwords": "google", "youtube": "google"}

FACT_COLS = ["date", "client", "platform", "campaign_id", "campaign_name", "status", "daily_budget",
             "spend", "impressions", "clicks", "reach", "frequency", "frequency_7d",
             "platform_conv", "platform_value", "crm_leads", "crm_orders", "crm_revenue", "currency"]


def norm_name(s: str) -> str:
    s = str(s).lower()
    s = re.sub(r"\d{1,4}[./-]\d{1,2}([./-]\d{2,4})?", "", s)
    return re.sub(r"[\s_\-–—/|.]+", "", s)


def _attribute(events: pd.DataFrame, ads: pd.DataFrame) -> pd.DataFrame:
    """Додає колонки platform, campaign_id (None = unattributed), paid."""
    if events.empty:
        return events.assign(platform=None, campaign_id=None, paid=False)
    e = events.copy()
    e["platform"] = e["utm_source"].str.lower().str.strip().map(SOURCE_MAP)
    e["paid"] = e["platform"].notna()
    ids = {(p, str(c)) for p, c in ads[["platform", "campaign_id"]].drop_duplicates().itertuples(index=False)}
    by_name = {(p, norm_name(n)): str(c)
               for p, c, n in ads[["platform", "campaign_id", "campaign_name"]].drop_duplicates().itertuples(index=False)}

    def match(row):
        if not row.paid or not row.utm_campaign:
            return None
        if (row.platform, str(row.utm_campaign)) in ids:
            return str(row.utm_campaign)
        return by_name.get((row.platform, norm_name(row.utm_campaign)))

    e["campaign_id"] = [match(r) for r in e.itertuples(index=False)]
    return e


def _w(e: pd.DataFrame) -> pd.Series:
    """Вага події: 1 для рядка CRM, n для агрегованих джерел (GA4)."""
    return e["n"].astype(float) if "n" in e.columns else pd.Series(1.0, index=e.index)


def build_fact(client: dict, since: dt.date, until: dt.date) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Повертає (fact_daily, attribution_daily)."""
    ads = pd.concat([meta.load(client, since, until), google_ads.load(client, since, until)], ignore_index=True)
    ads["campaign_id"] = ads["campaign_id"].astype(str)
    for c in ["reach", "frequency", "frequency_7d", "daily_budget"]:
        if c not in ads.columns:
            ads[c] = np.nan
    orders, leads = crm.load(client, since, until)
    has_crm = not (orders.empty and leads.empty)

    o = _attribute(orders[orders.get("status", "") != "canceled"] if not orders.empty else orders, ads)
    l = _attribute(leads, ads)

    def agg(e, value_col=None):
        m = e[e["campaign_id"].notna()] if not e.empty else e
        if m.empty:
            return pd.DataFrame(columns=["date", "platform", "campaign_id", "n", "v"])
        m = m.assign(_w=_w(m))
        g = m.groupby(["date", "platform", "campaign_id"])
        res = g["_w"].sum().rename("n").to_frame()
        res["v"] = g[value_col].sum() if value_col else 0.0
        return res.reset_index()

    ao, al = agg(o, "total"), agg(l)
    fact = ads.merge(ao.rename(columns={"n": "crm_orders", "v": "crm_revenue"}),
                     on=["date", "platform", "campaign_id"], how="left")
    fact = fact.merge(al[["date", "platform", "campaign_id", "n"]].rename(columns={"n": "crm_leads"}),
                      on=["date", "platform", "campaign_id"], how="left")
    for c in ["crm_orders", "crm_revenue", "crm_leads"]:
        fact[c] = fact[c].fillna(0.0) if has_crm else np.nan

    # --- атрибуція по днях: частка unattributed і CRM-підсумки по джерелах ---
    dates = pd.date_range(since, until).strftime("%Y-%m-%d")
    att = pd.DataFrame({"date": dates})
    for name, e in (("orders", o), ("leads", l)):
        if e.empty:
            att[f"unattr_{name}"] = np.nan
            att[f"paid_{name}"] = 0
            continue
        p = e[e["paid"]].assign(_w=lambda x: _w(x))
        tot = p.groupby("date")["_w"].sum()
        un = p[p["campaign_id"].isna()].groupby("date")["_w"].sum()
        att[f"paid_{name}"] = att["date"].map(tot).fillna(0)
        att[f"unattr_{name}"] = (att["date"].map(un).fillna(0) / att[f"paid_{name}"].replace(0, np.nan))
        for plat in ("meta", "google"):
            att[f"crm_{name}_{plat}"] = att["date"].map(
                p[p["platform"] == plat].groupby("date")["_w"].sum()).fillna(0)
    for name in ("orders", "leads"):
        u = att[f"unattr_{name}"]
        base = u.shift(1).rolling(7, min_periods=3).median()
        att[f"attr_factor_{name}"] = ((1 - base) / (1 - u)).clip(1, 3).fillna(1.0)

    if has_crm:
        f = fact.merge(att[["date", "attr_factor_orders", "attr_factor_leads"]], on="date", how="left")
        fact["crm_orders"] = f["crm_orders"] * f["attr_factor_orders"]
        fact["crm_revenue"] = f["crm_revenue"] * f["attr_factor_orders"]
        fact["crm_leads"] = f["crm_leads"] * f["attr_factor_leads"]

    fact["client"] = client["id"]
    fact["currency"] = client.get("currency", "USD")
    fact = fact[FACT_COLS].sort_values(["platform", "campaign_id", "date"]).reset_index(drop=True)
    return fact, att
