"""Збирання даних звіту: KPI, флаги, контекст кампаній, тижневі зрізи.

Усі числа рахуються тут і округлюються до 2 знаків — саме вони йдуть і в текст звіту,
і в payload для Claude, тож перевірка чисел у src/insights.py звіряє з тим самим.
"""
from __future__ import annotations

import csv
import datetime as dt

import numpy as np
import pandas as pd

from src import anomalies, metrics
from src.config import ROOT


def r2(x):
    if x is None:
        return None
    try:
        if np.isnan(x):
            return None
    except TypeError:
        return x
    return round(float(x), 2)


def _clean(obj):
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    if isinstance(obj, (float, np.floating, int, np.integer)) and not isinstance(obj, bool):
        return r2(float(obj))
    return obj


KPI_ROWS = [("spend", "Витрати"), ("conv", "Конверсії"), ("revenue", "Дохід"), ("roas", "ROAS"),
            ("cpa", "CPA"), ("ctr", "CTR, %"), ("cpm", "CPM")]


def conv_label(client: dict) -> str:
    basis, data = client["kpi"]["basis"], client["kpi"].get("data", "crm")
    word = "Замовлення" if basis == "orders" else "Ліди"
    return f"{word} ({'CRM' if data == 'crm' else 'платформа'})"


def kpi_table(df: pd.DataFrame, date: dt.date) -> list[dict]:
    d = str(date)
    start7 = str(date - dt.timedelta(days=7))
    day = metrics.totals(df[df["date"] == d])
    prev = metrics.daily_totals(df[(df["date"] >= start7) & (df["date"] < d)])
    rows = []
    for k, label in KPI_ROWS:
        avg = float(prev[k].mean()) if len(prev) and k in prev else np.nan
        v = day[k]
        delta = (v / avg - 1) if avg and not np.isnan(avg) and not np.isnan(v) else np.nan
        rows.append({"metric": k, "label": label, "yesterday": r2(v), "avg_7d": r2(avg), "delta": r2(delta)})
    return rows


def campaign_context(df: pd.DataFrame, date: dt.date, top: int = 12) -> list[dict]:
    d, start7 = str(date), str(date - dt.timedelta(days=7))
    out = []
    for (plat, cid), g in df.groupby(["platform", "campaign_id"]):
        day = metrics.totals(g[g["date"] == d])
        wk = g[(g["date"] >= start7) & (g["date"] < d)]
        if day["spend"] == 0 and wk["spend"].sum() == 0:
            continue
        w = metrics.totals(wk)
        out.append({"platform": plat, "campaign": g["campaign_name"].iloc[-1], "status": g["status"].iloc[-1],
                    "spend": r2(day["spend"]), "spend_avg_7d": r2(w["spend"] / 7),
                    "conv": r2(day["conv"]), "conv_avg_7d": r2(w["conv"] / 7),
                    "cpa": r2(day["cpa"]), "cpa_7d": r2(w["cpa"]), "roas": r2(day["roas"]), "roas_7d": r2(w["roas"]),
                    "ctr": r2(day["ctr"]), "ctr_7d": r2(w["ctr"])})
    out.sort(key=lambda x: -(x["spend_avg_7d"] or 0))
    return out[:top]


def flags_payload(flags: list[dict]) -> list[dict]:
    return [{"severity": f["severity"], "title": anomalies.flag_title(f), "rules": f["rules"],
             "details": [s["text"] for s in f["signals"]],
             "values": _clean({s["rule"]: s["values"] for s in f["signals"]})} for f in flags]


def daily(df: pd.DataFrame, att: pd.DataFrame, date: dt.date, client: dict, rules: dict) -> dict:
    pac = metrics.pacing(df, date, client.get("targets", {}).get("monthly_budget") or 0)
    sigs = anomalies.detect(df, att, date, client, rules, pac)
    flags = anomalies.group_flags(sigs)
    return {
        "mode": "daily", "client_id": client["id"], "client": client["name"], "date": str(date),
        "currency": client.get("currency", ""), "kpi": {"basis": client["kpi"]["basis"],
                                                        "data": client["kpi"].get("data", "crm"),
                                                        "conv_label": conv_label(client)},
        "targets": client.get("targets", {}), "kpi_table": kpi_table(df, date),
        "pacing": _clean(pac), "flags": flags, "campaigns": campaign_context(df, date),
        "platforms": sorted(df["platform"].unique().tolist()),
    }


def _period(df, start, end):
    return df[(df["date"] >= str(start)) & (df["date"] <= str(end))]


def read_feedback(client_id: str, start: dt.date, end: dt.date) -> dict:
    p = ROOT / "feedback.csv"
    res = {"useful": 0, "false_alarm": 0, "knew": 0}
    if not p.exists():
        return res
    with open(p, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("client") == client_id and str(start) <= row.get("date", "") <= str(end):
                res[row["answer"]] = res.get(row["answer"], 0) + 1
    return res


def weekly(df: pd.DataFrame, att: pd.DataFrame, end: dt.date, client: dict, rules: dict) -> dict:
    """Тиждень = 7 днів до end включно, порівняння з попередніми 7 днями."""
    start = end - dt.timedelta(days=6)
    pstart, pend = start - dt.timedelta(days=7), start - dt.timedelta(days=1)
    cur, prev = _period(df, start, end), _period(df, pstart, pend)

    channels = []
    for plat in sorted(df["platform"].unique()):
        a, b = metrics.totals(cur[cur["platform"] == plat]), metrics.totals(prev[prev["platform"] == plat])
        row = {"platform": plat}
        for k in ["spend", "conv", "revenue", "cpa", "roas"]:
            row[k] = r2(a[k])
            row[f"{k}_prev"] = r2(b[k])
            row[f"{k}_wow"] = r2(a[k] / b[k] - 1) if b[k] and not np.isnan(b[k]) and not np.isnan(a[k]) else None
        channels.append(row)
    tot_a, tot_b = metrics.totals(cur), metrics.totals(prev)
    total = {k: r2(tot_a[k]) for k in ["spend", "conv", "revenue", "cpa", "roas", "ctr"]}
    total.update({f"{k}_wow": r2(tot_a[k] / tot_b[k] - 1) if tot_b[k] and not np.isnan(tot_b[k]) else None
                  for k in ["spend", "conv", "revenue", "cpa", "roas", "ctr"]})

    camps = []
    min_spend = max(1.0, tot_a["spend"] * 0.03)
    for (plat, cid), g in cur.groupby(["platform", "campaign_id"]):
        t = metrics.totals(g)
        if t["spend"] >= min_spend and not np.isnan(t["roas"]):
            camps.append({"platform": plat, "campaign": g["campaign_name"].iloc[-1], "spend": r2(t["spend"]),
                          "roas": r2(t["roas"]), "cpa": r2(t["cpa"]), "conv": r2(t["conv"])})
    camps.sort(key=lambda x: -x["roas"])

    day_flags, counts = [], {}
    for i in range(7):
        d = start + dt.timedelta(days=i)
        # pacing — кумулятивна метрика, у тижневому списку показуємо лише на кінець тижня
        pac = metrics.pacing(df, d, client.get("targets", {}).get("monthly_budget") or 0) if d == end else None
        fl = anomalies.group_flags(anomalies.detect(df, att, d, client, rules, pac))
        for f in fl:
            day_flags.append({"date": str(d), "severity": f["severity"], "title": anomalies.flag_title(f),
                              "rules": f["rules"]})
            for r in f["rules"]:
                counts[r] = counts.get(r, 0) + 1

    # план бюджету на наступний тиждень: рівномірно розкласти залишок місяця
    budget = client.get("targets", {}).get("monthly_budget") or 0
    pac = metrics.pacing(df, end, budget)
    left_days = pac["days_in_month"] - pac["day"]
    plan = None
    if budget and left_days > 0:
        per_day = (budget - pac["mtd_spend"]) / left_days
        shares = {c["platform"]: (c["spend"] or 0) / tot_a["spend"] for c in channels} if tot_a["spend"] else {}
        plan = {"per_day": r2(per_day), "next_7d": r2(per_day * min(7, left_days)),
                "by_platform": {p: r2(per_day * min(7, left_days) * s) for p, s in shares.items()},
                "current_per_day": r2(tot_a["spend"] / 7)}

    return {
        "mode": "weekly", "client_id": client["id"], "client": client["name"], "date": str(end),
        "period": f"{start} — {end}", "prev_period": f"{pstart} — {pend}",
        "currency": client.get("currency", ""), "kpi": {"basis": client["kpi"]["basis"],
                                                        "data": client["kpi"].get("data", "crm"),
                                                        "conv_label": conv_label(client)},
        "targets": client.get("targets", {}), "total": total, "channels": channels,
        "top3": camps[:3], "bottom3": camps[3:][-3:][::-1],  # антитоп — лише з тих, що не в топі
        "flags_week": day_flags, "flag_counts": counts,
        "feedback": read_feedback(client["id"], start, end), "pacing": _clean(pac), "budget_plan": plan,
    }


def llm_payload(rep: dict) -> dict:
    """Компактний JSON для Claude — без службових полів і персональних даних."""
    p = {k: v for k, v in rep.items() if k not in ("flags", "client_id")}
    if rep["mode"] == "daily":
        p["flags"] = flags_payload(rep["flags"])
    return _clean(p)
