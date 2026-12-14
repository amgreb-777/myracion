"""Метрики: CTR, CPC, CPM, CPA (платформа і CRM), ROAS, CR, pacing."""
from __future__ import annotations

import calendar
import datetime as dt

import numpy as np
import pandas as pd


def _div(a, b):
    a = pd.Series(a, dtype=float) if not isinstance(a, pd.Series) else a.astype(float)
    b = pd.Series(b, dtype=float) if not isinstance(b, pd.Series) else b.astype(float)
    return a.div(b.where(b != 0))


def kpi_cols(client: dict) -> tuple[str, str]:
    """Яку колонку брати як конверсію і дохід для CPA/ROAS."""
    basis, data = client["kpi"]["basis"], client["kpi"].get("data", "crm")
    if data == "crm":
        return ("crm_leads" if basis == "leads" else "crm_orders"), "crm_revenue"
    return "platform_conv", "platform_value"


def add_metrics(fact: pd.DataFrame, client: dict) -> pd.DataFrame:
    df = fact.copy()
    conv, rev = kpi_cols(client)
    df["conv"] = df[conv]
    df["revenue"] = df[rev]
    df["ctr"] = _div(df["clicks"], df["impressions"]) * 100
    df["cpc"] = _div(df["spend"], df["clicks"])
    df["cpm"] = _div(df["spend"], df["impressions"]) * 1000
    df["cpa"] = _div(df["spend"], df["conv"])
    df["cpa_platform"] = _div(df["spend"], df["platform_conv"])
    df["roas"] = _div(df["revenue"], df["spend"])
    df["cr"] = _div(df["conv"], df["clicks"]) * 100
    df["cr_lead_order"] = _div(df["crm_orders"], df["crm_leads"]) * 100
    return df


def totals(df: pd.DataFrame) -> dict:
    s = {k: float(df[k].sum()) for k in ["spend", "impressions", "clicks", "conv", "revenue",
                                          "platform_conv", "platform_value"]}
    s["ctr"] = s["clicks"] / s["impressions"] * 100 if s["impressions"] else np.nan
    s["cpm"] = s["spend"] / s["impressions"] * 1000 if s["impressions"] else np.nan
    s["cpa"] = s["spend"] / s["conv"] if s["conv"] else np.nan
    s["roas"] = s["revenue"] / s["spend"] if s["spend"] else np.nan
    s["cr"] = s["conv"] / s["clicks"] * 100 if s["clicks"] else np.nan
    return s


def daily_totals(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({d: totals(g) for d, g in df.groupby("date")}).T.sort_index()


def pacing(df: pd.DataFrame, date: dt.date, monthly_budget: float) -> dict:
    first = date.replace(day=1)
    mtd = float(df[(df["date"] >= str(first)) & (df["date"] <= str(date))]["spend"].sum())
    dim = calendar.monthrange(date.year, date.month)[1]
    elapsed = date.day / dim
    share = mtd / monthly_budget if monthly_budget else np.nan
    return {"mtd_spend": mtd, "budget": monthly_budget, "budget_share": share, "month_share": elapsed,
            "pace": share / elapsed - 1 if monthly_budget else np.nan,
            "forecast": mtd / date.day * dim, "days_in_month": dim, "day": date.day,
            # готові відсотки (1 знак) — щоб у звіті й у payload для LLM були ті самі числа
            "budget_share_pct": round(share * 100, 1) if monthly_budget else np.nan,
            "month_share_pct": round(elapsed * 100, 1)}
