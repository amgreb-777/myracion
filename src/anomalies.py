"""Anomaly engine: правила з Частини 1.4, пороги в config/rules.yaml.

Кожне правило повертає сигнали; сигнали однієї кампанії групуються в один флаг
(severity = найвища), щоб таргетолог бачив одну картку на кампанію.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

SEV_ORDER = {"crit": 0, "warn": 1, "info": 2}
SEV_UA = {"crit": "Критично", "warn": "Увага", "info": "Інфо"}
METRIC_UA = {"cpa": "CPA", "ctr": "CTR", "cpm": "CPM", "cr": "CR", "roas": "ROAS"}
PLATFORM_UA = {"meta": "Meta", "google": "Google"}


def fmt(x: float, d: int = 2) -> str:
    """Число для тексту флагу: без зайвих нулів, з пробілом-розділювачем тисяч."""
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    if abs(x) >= 100:
        return f"{x:,.0f}".replace(",", " ")
    return f"{x:.{d}f}".rstrip("0").rstrip(".") if d else f"{x:.0f}"


def pct(x: float) -> str:
    return f"{x * 100:+.0f}%"


def complete_days(df: pd.DataFrame) -> pd.DataFrame:
    """Дні без рядка в API = нульова доставка: дозаповнюємо нулями по кожній кампанії."""
    if df.empty:
        return df
    dates = pd.date_range(df["date"].min(), df["date"].max()).strftime("%Y-%m-%d")
    out = []
    zero = ["spend", "impressions", "clicks", "platform_conv", "platform_value"]
    for (_, _), g in df.groupby(["platform", "campaign_id"], sort=False):
        g = g.set_index("date").reindex(dates)
        g[zero] = g[zero].fillna(0)
        for c in ["crm_leads", "crm_orders", "crm_revenue"]:
            if g[c].notna().any():
                g[c] = g[c].fillna(0)
        for c in ["client", "platform", "campaign_id", "campaign_name", "status", "daily_budget", "currency"]:
            g[c] = g[c].ffill().bfill()
        out.append(g.reset_index(names="date"))
    return pd.concat(out, ignore_index=True)


def _sig(date, c, rule, sev, text, **values):
    return {"date": str(date), "scope": "campaign", "platform": c["platform"], "campaign_id": c["campaign_id"],
            "campaign_name": c["campaign_name"], "rule": rule, "severity": sev, "text": text,
            "values": {k: (None if (isinstance(v, float) and np.isnan(v)) else v) for k, v in values.items()}}


def campaign_signals(g: pd.DataFrame, date: dt.date, client: dict, rules: dict,
                     client_spend_7d: float | None = None) -> list[dict]:
    """g — fact_daily з метриками по одній кампанії, відсортований за датою."""
    g = g.sort_values("date").reset_index(drop=True)
    idx = g.index[g["date"] == str(date)]
    if len(idx) == 0:
        return []
    i = int(idx[0])
    row = g.loc[i]
    prev7 = g.loc[max(0, i - 7):i - 1]
    mv = rules["min_volume"]
    vol_ok = row["impressions"] >= mv["impressions"] and row["clicks"] >= mv["clicks"]
    out = []
    cur = client.get("currency", "")

    # Нульова доставка: активна, бюджет > 0 (або витрачала останні 3 дні), spend = 0
    recent = g.loc[max(0, i - 3):i - 1, "spend"].sum()
    budget = row.get("daily_budget")
    has_budget = (pd.notna(budget) and budget > 0) or recent > 0
    if row["status"] == "ACTIVE" and has_budget and row["spend"] == 0 and recent > 0:
        b = f"бюджет {fmt(budget)}/день" if pd.notna(budget) and budget > 0 else f"за 3 попередні дні витрачено {fmt(recent)}"
        out.append(_sig(date, row, "zero_delivery", "crit",
                        f"активна, {b}, витрати 0 — перевірити оплату, статус і модерацію оголошень",
                        spend=0.0, daily_budget=budget, spend_prev3=recent))
        return out  # інші правила на нульовому обсязі не мають сенсу

    # Стрибок витрат: spend_d / медіана 7д − 1 (обсяг перевіряємо по бейзлайну)
    base_spend = prev7["spend"].median() if len(prev7) else np.nan
    base_impr = prev7["impressions"].median() if len(prev7) else 0
    cfg = rules["spend_jump"]
    # стрибок має бути відчутним для клієнта: |Δspend| ≥ min_delta_share × денні витрати клієнта
    # (±40% на кампанії за $20/день при бюджеті $800/день — шум)
    big_enough = (not client_spend_7d or pd.isna(base_spend)
                  or abs(row["spend"] - base_spend) >= cfg.get("min_delta_share", 0) * client_spend_7d)
    if pd.notna(base_spend) and base_spend > 0 and base_impr >= mv["impressions"] and big_enough:
        d = row["spend"] / base_spend - 1
        sev = "crit" if abs(d) >= cfg["crit"] else "warn" if abs(d) >= cfg["warn"] else None
        if sev:
            cpc_base = (prev7["spend"].sum() / prev7["clicks"].sum()) if prev7["clicks"].sum() else np.nan
            extra = f", CPC {pct(row['cpc'] / cpc_base - 1)}" if pd.notna(cpc_base) and pd.notna(row["cpc"]) else ""
            out.append(_sig(date, row, "spend_jump", sev,
                            f"витрати {fmt(row['spend'])} проти медіани 7д {fmt(base_spend)} ({pct(d)}){extra}",
                            spend=row["spend"], spend_median_7d=base_spend, change=d, cpc=row["cpc"],
                            cpc_7d=cpc_base))

    if not vol_ok:
        return out

    # Z-score KPI (історія — 14 днів до звітного)
    zc = rules["zscore"]
    hist = g.loc[max(0, i - zc["window"]):i - 1]
    for m in zc["metrics"]:
        h = hist[m].dropna()
        if len(h) < zc["min_periods"] or pd.isna(row[m]) or h.std() == 0:
            continue
        z = (row[m] - h.mean()) / h.std()
        sev = "crit" if abs(z) >= zc["crit"] else "warn" if abs(z) >= zc["warn"] else None
        if sev:
            out.append(_sig(date, row, f"zscore_{m}", sev,
                            f"{METRIC_UA[m]} {fmt(row[m])} проти середнього 14д {fmt(h.mean())} (z = {z:.1f})",
                            value=row[m], mean_14d=h.mean(), z=z))

    # CPA vs ціль
    target = client.get("targets", {}).get("cpa")
    cfg = rules["cpa_vs_target"]
    if target and pd.notna(row["conv"]):
        def over(r):
            enough = r["conv"] >= cfg["min_conversions"] or r["spend"] >= target * cfg["min_conversions"]
            return enough and r["spend"] / max(r["conv"], 1) / target > cfg["warn"]
        if over(row):
            n = 1
            while n < cfg["crit_days_in_row"] and i - n >= 0 and over(g.loc[i - n]):
                n += 1
            sev = "crit" if n >= cfg["crit_days_in_row"] else "warn"
            cpa = row["spend"] / max(row["conv"], 1)
            tail = f", {n}-й день поспіль" if n > 1 else ""
            out.append(_sig(date, row, "cpa_vs_target", sev,
                            f"CPA {fmt(cpa)} при цілі {fmt(target)} ({cpa / target:.1f}×){tail}; "
                            f"витрати {fmt(row['spend'])}, конверсій {fmt(row['conv'], 0)}",
                            cpa=cpa, target=target, ratio=cpa / target, days_in_row=n,
                            spend=row["spend"], conv=row["conv"]))

    # Падіння ROAS до середнього 7д
    r7 = prev7["roas"].dropna()
    n_orders = row["crm_orders"] if pd.notna(row["crm_orders"]) else row["platform_conv"]
    if pd.notna(row["roas"]) and len(r7) >= 3 and r7.mean() > 0 and n_orders >= rules["roas_drop"].get("min_orders", 0):
        ratio = row["roas"] / r7.mean()
        cfg = rules["roas_drop"]
        sev = "crit" if ratio < cfg["crit"] else "warn" if ratio < cfg["warn"] else None
        if sev:
            out.append(_sig(date, row, "roas_drop", sev,
                            f"ROAS {fmt(row['roas'])} проти середнього 7д {fmt(r7.mean())} ({pct(ratio - 1)})",
                            roas=row["roas"], roas_7d=r7.mean(), ratio=ratio))

    # Вигорання креативу (лише Meta): frequency 7д > 4 і CTR −30% до бейзлайну при стабільному CPM
    if row["platform"] == "meta":
        cfg = rules["creative_fatigue"]
        w7 = g.loc[max(0, i - 6):i]
        if pd.notna(row.get("frequency_7d")):
            f7 = row["frequency_7d"]
        else:  # оцінка: покази 7д / максимальне денне охоплення 7д
            f7 = w7["impressions"].sum() / w7["reach"].max() if w7["reach"].max() else np.nan
        base = g.loc[max(0, i - 14):max(0, i - 8)]
        last3 = g.loc[max(0, i - 2):i]
        if len(base) >= 5 and pd.notna(f7) and f7 > cfg["frequency_7d"]:
            ctr_b = base["clicks"].sum() / base["impressions"].sum() if base["impressions"].sum() else np.nan
            ctr_3 = last3["clicks"].sum() / last3["impressions"].sum() if last3["impressions"].sum() else np.nan
            cpm_b = base["spend"].sum() / base["impressions"].sum() if base["impressions"].sum() else np.nan
            cpm_3 = last3["spend"].sum() / last3["impressions"].sum() if last3["impressions"].sum() else np.nan
            if pd.notna(ctr_b) and ctr_b > 0 and pd.notna(cpm_b) and cpm_b > 0:
                ctr_d, cpm_d = ctr_3 / ctr_b - 1, cpm_3 / cpm_b - 1
                if ctr_d <= -cfg["ctr_drop"] and abs(cpm_d) <= cfg["cpm_stable"]:
                    out.append(_sig(date, row, "creative_fatigue", "info",
                                    f"frequency 7д {fmt(f7, 1)}, CTR {pct(ctr_d)} до бейзлайну при CPM {pct(cpm_d)}"
                                    " — потрібні нові креативи",
                                    frequency_7d=f7, ctr_change=ctr_d, cpm_change=cpm_d))
    return out


def client_signals(df: pd.DataFrame, att: pd.DataFrame, date: dt.date, client: dict, rules: dict,
                   pacing: dict | None) -> list[dict]:
    out = []
    d = str(date)

    def sig(rule, sev, text, **values):
        out.append({"date": d, "scope": "client", "platform": None, "campaign_id": None,
                    "campaign_name": "трекінг" if rule == "tracking_gap" else "бюджет",
                    "rule": rule, "severity": sev, "text": text, "values": values})

    # Розрив трекінгу: частка unattributed і розбіжність платформа vs CRM
    cfg = rules["tracking_gap"]
    basis = client["kpi"]["basis"]
    a = att[att["date"] == d]
    if len(a) and pd.notna(a.iloc[0].get(f"unattr_{basis}")) and a.iloc[0][f"paid_{basis}"] > 0:
        a = a.iloc[0]
        u = a[f"unattr_{basis}"]
        parts, worst = [], 0.0
        if u > cfg["unattributed"]:
            parts.append(f"без utm_campaign {u * 100:.0f}% платних {('замовлень' if basis == 'orders' else 'лідів')} "
                         f"при нормі до {cfg['unattributed'] * 100:.0f}%")
            worst = max(worst, u)
        day = df[df["date"] == d]
        mism = {}
        for plat in ("meta", "google"):
            crm_n = a.get(f"crm_{basis}_{plat}", 0)
            pconv = day[day["platform"] == plat]["platform_conv"].sum()
            if crm_n and crm_n >= 10:
                m = abs(pconv - crm_n) / crm_n
                mism[plat] = m
                if m > cfg["mismatch"]:
                    parts.append(f"{PLATFORM_UA[plat]} показує {fmt(pconv, 0)} конверсій, у CRM з utm_source "
                                 f"{('facebook' if plat == 'meta' else 'google')} — {fmt(crm_n, 0)} ({pct(pconv / crm_n - 1)})")
                    worst = max(worst, m)
        if parts:
            sev = "crit" if worst > cfg["crit"] else "warn"
            sig("tracking_gap", sev, "; ".join(parts), unattributed_share=u, mismatch=mism,
                attribution_factor=float(a.get(f"attr_factor_{basis}", 1.0)))

    # Pacing бюджету
    if pacing and pd.notna(pacing.get("pace")):
        cfg = rules["pacing"]
        p = pacing["pace"]
        sev = "crit" if abs(p) >= cfg["crit"] else "warn" if abs(p) >= cfg["warn"] else None
        if sev:
            sig("pacing", sev,
                f"MTD {fmt(pacing['mtd_spend'])} з {fmt(pacing['budget'])} = {pacing['budget_share_pct']:.1f}% бюджету "
                f"при {pacing['month_share_pct']:.1f}% місяця; при цьому темпі місяць закриється на ~{fmt(pacing['forecast'])}",
                **pacing)
    return out


def detect(df: pd.DataFrame, att: pd.DataFrame, date: dt.date, client: dict, rules: dict,
           pacing: dict | None = None) -> list[dict]:
    sigs = []
    d0 = str(date - dt.timedelta(days=7))
    prev = df[(df["date"] >= d0) & (df["date"] < str(date))].groupby("date")["spend"].sum()
    client_spend_7d = float(prev.median()) if len(prev) else None
    for _, g in df.groupby(["platform", "campaign_id"], sort=False):
        sigs += campaign_signals(g, date, client, rules, client_spend_7d)
    sigs += client_signals(df, att, date, client, rules, pacing)
    return sigs


def group_flags(signals: list[dict]) -> list[dict]:
    """Сигнали → флаги: один флаг на кампанію (або на клієнтське правило)."""
    flags = {}
    for s in signals:
        key = (s["scope"], s["platform"], s["campaign_id"]) if s["scope"] == "campaign" else ("client", s["rule"])
        f = flags.setdefault(key, {"scope": s["scope"], "platform": s["platform"], "campaign_id": s["campaign_id"],
                                   "campaign_name": s["campaign_name"], "date": s["date"], "signals": []})
        f["signals"].append(s)
    out = []
    for f in flags.values():
        f["signals"].sort(key=lambda s: SEV_ORDER[s["severity"]])
        f["severity"] = f["signals"][0]["severity"]
        f["rules"] = [s["rule"] for s in f["signals"]]
        out.append(f)
    return sorted(out, key=lambda f: (SEV_ORDER[f["severity"]], f["campaign_name"] or ""))


def flag_title(f: dict) -> str:
    if f["scope"] == "client":
        return f"{SEV_UA[f['severity']]} · {f['campaign_name']}"
    return f"{SEV_UA[f['severity']]} · {PLATFORM_UA.get(f['platform'], f['platform'])} «{f['campaign_name']}»"


def flag_text(f: dict) -> str:
    return f"{flag_title(f)}: " + "; ".join(s["text"] for s in f["signals"]) + "."


# --- функції зі скелета ТЗ (2.3), для сумісності та тестів ---
def zscore_flags(df: pd.DataFrame, metric: str, cfg: dict) -> pd.DataFrame:
    """df: fact_daily по одній кампанії, відсортований за date."""
    hist = df[metric].shift(1).rolling(cfg["window"], min_periods=cfg.get("min_periods", 7))
    df[f"{metric}_z"] = (df[metric] - hist.mean()) / hist.std()
    z = df[f"{metric}_z"].abs()
    df[f"{metric}_sev"] = pd.cut(z, [-1, cfg["warn"], cfg["crit"], 1e9], labels=["ok", "warn", "crit"])
    return df


def spend_jump_status(today: float, last7: pd.Series, cfg: dict) -> str:
    base = last7.median()
    if base == 0:
        return "ok"
    d = today / base - 1
    return "crit" if abs(d) >= cfg["crit"] else "warn" if abs(d) >= cfg["warn"] else "ok"
