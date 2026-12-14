"""Ручний перерахунок: join по UTM і метрики збігаються з fact_daily."""
import pandas as pd

from src.config import ROOT
from tests.conftest import DATE


def test_join_matches_raw_crm(prepared):
    _, att, _, fact = prepared["client_b"]
    leads = pd.read_csv(ROOT / "data/synthetic/crm_leads.csv", dtype=str, keep_default_na=False)
    for d, cid in [("2026-11-20", "220001"), ("2026-12-01", "990001"), ("2026-12-10", "220003")]:
        raw = ((leads["client"] == "client_b") & (leads["created_at"].str[:10] == d) & (leads["utm_campaign"] == cid)).sum()
        row = fact[(fact["date"] == d) & (fact["campaign_id"] == cid)].iloc[0]
        factor = att.loc[att["date"] == d, "attr_factor_leads"].iloc[0]
        assert abs(row["crm_leads"] - raw * factor) < 1e-6


def test_metrics_recompute(prepared):
    df = prepared["client_a"][0]
    r = df[(df["date"] == str(DATE)) & (df["campaign_name"] == "Search Brand")].iloc[0]
    assert abs(r["cpa"] - r["spend"] / r["crm_orders"]) < 1e-9
    assert abs(r["ctr"] - r["clicks"] / r["impressions"] * 100) < 1e-9
    assert abs(r["cpm"] - r["spend"] / r["impressions"] * 1000) < 1e-9


def test_utm_break_detected_in_attribution(prepared):
    att = prepared["client_a"][1]
    u = att.set_index("date")["unattr_orders"]
    assert u[str(DATE)] > 0.20 and u["2026-12-12"] < 0.10
