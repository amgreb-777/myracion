"""Експорт результатів Daily Pulse у файли для дашборда (артефакт типу Data).

    python scripts/export_dashboard.py --config config/clients.real.yaml --date 2026-12-13 \
        --out /tmp/dash [--checks checks.json]

Кожен файл — JSON {rows, meta}: рядки для однієї таблиці/графіка, а в meta — код цього скрипта,
щоб у дашборді було видно, як пораховано кожне число. Рахує той самий пайплайн, що й src.run
(build_fact → metrics → anomalies → report), тож цифри збігаються зі звітами.

Файли: daily_meta / daily_google (по днях і платформах), kpi (вчора vs 7д), campaigns, flags,
channels_week (тиждень до тижня), pacing, insights (з reports/**/insights/*.json), notes
(попередження, напр. синтетичний GA4), runs (журнал запусків), checks (перевірка підсистем,
якщо передано --checks). Персональних даних немає — лише агрегати.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import report  # noqa: E402
from src.anomalies import complete_days, flag_text  # noqa: E402
from src.config import load_clients, load_rules  # noqa: E402
from src.ingest import ga4  # noqa: E402
from src.metrics import add_metrics  # noqa: E402
from src.normalize import build_fact  # noqa: E402

SEV = {"crit": "Критично", "warn": "Увага", "info": "Інфо"}


def _num(x, nd=2):
    try:
        if x is None or x != x:  # NaN
            return None
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config/clients.yaml")
    ap.add_argument("--date", required=True, type=dt.date.fromisoformat)
    ap.add_argument("--out", required=True)
    ap.add_argument("--checks", help="JSON зі списком перевірок підсистем")
    ap.add_argument("--days", type=int, default=60)
    a = ap.parse_args(argv)

    clients, _ = load_clients(a.config)
    rules = load_rules()
    real = "real" in Path(a.config).name
    rep_dir = ROOT / "reports" / ("real" if real else "")
    out = {k: [] for k in ["daily_meta", "daily_google", "kpi", "campaigns", "flags", "channels_week",
                           "pacing", "insights", "notes"]}

    for cid, c in clients.items():
        name = c["name"]
        ga4.SYNTHETIC.clear()
        fact, att = build_fact(c, a.date - dt.timedelta(days=a.days - 1), a.date)
        if fact.empty:
            continue
        g = fact.groupby(["date", "platform"], as_index=False)[
            ["spend", "platform_conv", "platform_value", "clicks", "impressions"]].sum()
        for r in g.itertuples():
            out["daily_google" if r.platform == "google" else "daily_meta"].append(
                {"client": name, "date": r.date, "platform": r.platform, "spend": _num(r.spend),
                 "conv": _num(r.platform_conv, 0), "revenue": _num(r.platform_value),
                 "clicks": int(r.clicks), "impressions": int(r.impressions)})
        if ga4.SYNTHETIC:
            out["notes"].append({"client": name, "note": "Дані GA4 (Google Ads і конверсії за UTM) — синтетичні: "
                                                          "реальний GA4 ще не підключений."})

        df = add_metrics(complete_days(fact), c)
        d = report.daily(df, att, a.date, c, rules)
        w = report.weekly(df, att, a.date, c, rules)
        for r in d["kpi_table"]:
            label = d["kpi"]["conv_label"] if r["metric"] == "conv" else r["label"]
            out["kpi"].append({"client": name, "metric": r["metric"], "label": label, "yesterday": _num(r["yesterday"]),
                               "avg_7d": _num(r["avg_7d"]), "delta_pct": _num((r["delta"] or 0) * 100, 0)
                               if r["delta"] is not None else None})
        for r in d["campaigns"]:
            out["campaigns"].append({"client": name, "platform": r["platform"], "campaign": r["campaign"],
                                     **{k: _num(r.get(k)) for k in ["spend", "spend_avg_7d", "conv", "conv_avg_7d",
                                                                    "cpa", "cpa_7d", "roas", "roas_7d"]}})
        for f in d["flags"]:
            out["flags"].append({"client": name, "period": "день", "date": str(a.date), "severity": SEV[f["severity"]],
                                 "rules": ", ".join(f["rules"]), "text": flag_text(f)})
        for f in w["flags_week"]:
            out["flags"].append({"client": name, "period": "тиждень", "date": f["date"],
                                 "severity": SEV[f["severity"]], "rules": ", ".join(f["rules"]), "text": f["title"]})
        for r in w["channels"]:
            out["channels_week"].append({"client": name, "platform": r["platform"],
                                         **{k: _num(r.get(k)) for k in ["spend", "spend_prev", "conv", "conv_prev",
                                                                        "cpa", "cpa_prev", "roas", "roas_prev"]}})
        p = d["pacing"]
        out["pacing"].append({"client": name, "budget": _num(p.get("budget")), "mtd_spend": _num(p.get("mtd_spend")),
                              "budget_share_pct": _num(p.get("budget_share_pct"), 1),
                              "month_share_pct": _num(p.get("month_share_pct"), 1),
                              "forecast": _num(p.get("forecast")),
                              "target_cpa": _num(c.get("targets", {}).get("cpa")),
                              "target_roas": _num(c.get("targets", {}).get("roas"))})
        for mode, suffix in (("день", ""), ("тиждень", "_weekly")):
            p = rep_dir / "insights" / f"{cid}_{a.date}{suffix}.json"
            if not p.exists():
                continue
            ins = json.loads(p.read_text(encoding="utf-8"))
            out["insights"].append({"client": name, "period": mode, "kind": "Підсумок", "title": "", "text": ins["summary"],
                                    "owner": "", "priority": ""})
            out["insights"] += [{"client": name, "period": mode, "kind": "Інсайт", "title": i["title"], "text": i["text"],
                                 "owner": "", "priority": ""} for i in ins["insights"]]
            out["insights"] += [{"client": name, "period": mode, "kind": "Дія", "title": "", "text": x["action"],
                                 "owner": x["owner"], "priority": x["priority"]} for x in ins["actions"]]
            out["insights"] += [{"client": name, "period": mode, "kind": "Питання клієнту", "title": "", "text": q,
                                 "owner": "", "priority": ""} for q in ins["questions_to_client"]]

    runs_path = ROOT / ("runs.real.csv" if real else "runs.csv")
    if runs_path.exists():
        with open(runs_path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))[-40:]
        names = {cid: c["name"] for cid, c in clients.items()}
        out["runs"] = [{"started_at": r["started_at"], "client": names.get(r["client"], r["client"]), "mode": r["mode"],
                        "report_date": r["report_date"], "duration_s": _num(r["duration_s"]),
                        "rows_ingested": int(r["rows_ingested"] or 0), "flags_crit": int(r["flags_crit"] or 0),
                        "flags_warn": int(r["flags_warn"] or 0), "llm_status": r["llm_status"], "status": r["status"]}
                       for r in rows]
    if a.checks:
        out["checks"] = json.loads(Path(a.checks).read_text(encoding="utf-8"))

    code = Path(__file__).read_text(encoding="utf-8")
    od = Path(a.out)
    od.mkdir(parents=True, exist_ok=True)
    for k, rows in out.items():
        meta = [{"label": "export_dashboard.py", "value": code, "type": "code", "lang": "python"},
                {"label": "Конфіг", "value": Path(a.config).name}, {"label": "Звітна дата", "value": str(a.date)}]
        if k == "checks":  # результати ручної перевірки, а не розрахунок скрипта
            meta = [{"label": "Джерело", "value": f"{Path(a.checks).name}: результати перевірки підсистем"},
                    {"label": "Звітна дата", "value": str(a.date)}]
        (od / f"{k}.json").write_text(json.dumps({"rows": rows, "meta": meta}, ensure_ascii=False), encoding="utf-8")
        print(f"{k}: {len(rows)}")


if __name__ == "__main__":
    main()
