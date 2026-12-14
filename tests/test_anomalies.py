"""Критерій готовності (Частина 2.6): 5 з 5 вшитих аномалій і ≤ 2 зайвих флаги на клієнта."""
import datetime as dt

import pandas as pd

from src.anomalies import detect, group_flags, spend_jump_status, zscore_flags
from tests.conftest import DATE

EXPECTED = {  # (кампанія або клієнтське правило) -> (правило, мінімальна severity)
    "Prospecting Broad": ("cpa_vs_target", "crit"),
    "Search Brand": ("spend_jump", "warn"),
    "трекінг": ("tracking_gap", "warn"),
    "Retargeting Video": ("creative_fatigue", "info"),
    "Retargeting Catalog": ("zero_delivery", "crit"),
}
SEV = {"crit": 0, "warn": 1, "info": 2}


def flags_for(prepared, clients, rules, cid, date=DATE):
    df, att, pac, _ = prepared[cid]
    return group_flags(detect(df, att, date, clients[cid], rules, pac))


def test_all_five_injected_anomalies_found(prepared, clients, rules):
    flags = {f["campaign_name"]: f for f in flags_for(prepared, clients, rules, "client_a")}
    for name, (rule, sev) in EXPECTED.items():
        assert name in flags, f"не знайдено флаг для «{name}»"
        sig = [s for s in flags[name]["signals"] if s["rule"] == rule]
        assert sig, f"«{name}»: очікували правило {rule}, є {flags[name]['rules']}"
        assert SEV[sig[0]["severity"]] <= SEV[sev], f"«{name}»: {rule} має severity {sig[0]['severity']}, очікували {sev}"


def test_cpa_crit_needs_two_days(prepared, clients, rules):
    """2026-12-12 — перший день аномалії: CPA вище цілі, але ще «увага», не «критично»."""
    flags = {f["campaign_name"]: f for f in flags_for(prepared, clients, rules, "client_a", DATE - dt.timedelta(days=1))}
    sig = [s for s in flags["Prospecting Broad"]["signals"] if s["rule"] == "cpa_vs_target"][0]
    assert sig["severity"] == "warn"


def test_false_flags_at_most_two_per_client(prepared, clients, rules):
    for cid in clients:
        flags = flags_for(prepared, clients, rules, cid)
        extra = [f["campaign_name"] for f in flags if not (cid == "client_a" and f["campaign_name"] in EXPECTED)]
        assert len(extra) <= 2, f"{cid}: зайві флаги {extra}"


def test_min_volume_guard(rules):
    """Правила KPI не спрацьовують на < 1000 показів / 30 кліків."""
    from src.anomalies import campaign_signals
    days = pd.date_range("2026-12-01", "2026-12-14").strftime("%Y-%m-%d")
    g = pd.DataFrame({"date": days, "platform": "meta", "campaign_id": "1", "campaign_name": "x", "status": "ACTIVE",
                      "daily_budget": 10.0, "spend": 10.0, "impressions": 500, "clicks": 10, "reach": 400,
                      "frequency": 1.2, "frequency_7d": None, "conv": 1.0, "revenue": 50.0, "cpa": 10.0,
                      "roas": 5.0, "ctr": 2.0, "cpm": 20.0, "cr": 10.0, "cpc": 1.0, "platform_conv": 1.0,
                      "crm_orders": 1.0})
    g.loc[13, ["cpa", "ctr"]] = [100.0, 0.1]
    client = {"targets": {"cpa": 5}, "currency": "USD"}
    assert not [s for s in campaign_signals(g, "2026-12-14", client, rules) if s["rule"].startswith("zscore")]


def test_skeleton_helpers(rules):
    """Функції зі скелета ТЗ (2.3) працюють як описано."""
    assert spend_jump_status(200, pd.Series([100] * 7), rules["spend_jump"]) == "crit"
    assert spend_jump_status(150, pd.Series([100] * 7), rules["spend_jump"]) == "warn"
    assert spend_jump_status(110, pd.Series([100] * 7), rules["spend_jump"]) == "ok"
    df = pd.DataFrame({"cpa": [10.0, 11, 9, 10, 10.5, 9.5, 10, 10.2, 9.8, 30]})
    out = zscore_flags(df, "cpa", rules["zscore"])
    assert out["cpa_sev"].iloc[-1] == "crit"


def test_weekly_top_and_bottom_do_not_overlap(prepared, clients, rules):
    from src import report
    for cid, (df, att, _, _) in prepared.items():
        for keep in (4, 5, 6, None):  # мало кампаній — антитоп не повторює топ
            ids = sorted(df["campaign_id"].unique())[:keep]
            rep = report.weekly(df[df["campaign_id"].isin(ids)], att, DATE, clients[cid], rules)
            top = {(c["platform"], c["campaign"]) for c in rep["top3"]}
            bottom = {(c["platform"], c["campaign"]) for c in rep["bottom3"]}
            assert not top & bottom, (cid, keep)
            assert len(rep["bottom3"]) <= 3
