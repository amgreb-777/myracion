"""CLI пайплайна «Daily Pulse».

    python -m src.run --client client_a --date 2026-12-13              # щоденний звіт
    python -m src.run --all-clients --mode weekly --date 2026-12-13     # тижневий
    python -m src.run --config config/clients.real.yaml --all-clients   # реальні клієнти
    python -m src.run --all-clients --no-llm                            # без блоку Claude

Кроки: ingest → normalize (fact_daily + UTM join) → metrics → anomalies → insights (Claude)
→ render (Markdown/HTML) → deliver (Telegram, Google Sheets) → log (runs.csv).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import uuid
from zoneinfo import ZoneInfo

from src import report, render
from src.anomalies import complete_days
from src.config import ROOT, load_clients, load_rules
from src.deliver import send_report
from src.ingest import ga4
from src.insights import build_insights, load_insights_file
from src.metrics import add_metrics
from src.normalize import build_fact

RUNS_HEADER = ["run_id", "client", "mode", "report_date", "started_at", "duration_s", "rows_ingested",
               "flags_crit", "flags_warn", "flags_info", "tokens_in", "tokens_out", "cost_usd", "llm_status",
               "delivered_at", "status", "error"]


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", file=sys.stderr)


def append_csv(path, header, row: dict) -> None:
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def run_client(client: dict, rules: dict, date: dt.date, mode: str, use_llm: bool, deliver: bool,
               out_dir, chat_override: str | None, real: bool, payload_out: bool = False,
               insights_file: str | None = None) -> dict:
    run_id = uuid.uuid4().hex[:8]
    t0 = time.time()
    rec = {"run_id": run_id, "client": client["id"], "mode": mode, "report_date": str(date),
           "started_at": dt.datetime.now().isoformat(timespec="seconds"), "status": "ok", "error": ""}
    try:
        # бейзлайн: 28 днів + вікна правил; Meta дозаписує конверсії до 7 днів — тягнемо з запасом
        since = date - dt.timedelta(days=45 if mode == "daily" else 50)
        ga4.SYNTHETIC.clear()
        fact, att = build_fact(client, since, date)
        rec["rows_ingested"] = len(fact)
        log(f"{client['id']}: ingest + join — {len(fact)} рядків fact_daily, "
            f"платформи: {', '.join(sorted(fact['platform'].unique())) or '—'}")
        if fact.empty:
            raise RuntimeError("немає даних за період")
        df = add_metrics(complete_days(fact), client)
        rep = report.daily(df, att, date, client, rules) if mode == "daily" else report.weekly(df, att, date, client, rules)
        if ga4.SYNTHETIC:
            rep["data_notes"] = ["Дані GA4 (Google Ads і конверсії за UTM) — СИНТЕТИЧНІ, згенеровані для перевірки "
                                 "пайплайна; реальний GA4 ще не підключений. Цифри Google і UTM не використовувати "
                                 "для рішень."]
        sev = [f["severity"] for f in (rep["flags"] if mode == "daily" else rep["flags_week"])]
        rec.update(flags_crit=sev.count("crit"), flags_warn=sev.count("warn"), flags_info=sev.count("info"))
        log(f"{client['id']}: флаги — crit {rec['flags_crit']}, warn {rec['flags_warn']}, info {rec['flags_info']}")

        ins, note = None, ""
        name = f"{client['id']}_{date}" + ("" if mode == "daily" else "_weekly")
        payload = report.llm_payload(rep)
        if payload_out:
            pdir = out_dir / "payloads"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"{client['id']}: payload для Claude → {os.path.relpath(pdir / name, ROOT)}.json")
        if insights_file or use_llm:
            ins, meta = load_insights_file(insights_file, payload) if insights_file else \
                build_insights(payload, client.get("llm", {}))
            rec.update(tokens_in=meta["tokens_in"], tokens_out=meta["tokens_out"], cost_usd=meta["cost_usd"],
                       llm_status=meta["llm_status"])
            if ins is None:
                note = meta["llm_error"] or meta["llm_status"]
                if meta["llm_status"] == "numbers_mismatch":
                    rec["status"] = "alert"
                log(f"{client['id']}: Claude — {meta['llm_status']}: {note}")
            else:
                log(f"{client['id']}: Claude ({meta['llm_status']}) — {meta['tokens_in']}+{meta['tokens_out']} токенів, ${meta['cost_usd']}")
        else:
            rec["llm_status"], note = "disabled", "запуск з --no-llm"

        md = render.daily_md(rep, ins, note) if mode == "daily" else render.weekly_md(rep, ins, note)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{name}.md").write_text(md, encoding="utf-8")
        (out_dir / f"{name}.html").write_text(render.md_to_html(md, f"{client['name']} {date}"), encoding="utf-8")
        log(f"{client['id']}: звіт → {os.path.relpath(out_dir / name, ROOT)}.md/.html")

        if mode == "daily":
            for i, f in enumerate(rep["flags"]):
                append_csv(out_dir / "flags_index.csv", ["run_id", "idx", "client", "date", "severity", "rules"],
                           {"run_id": run_id, "idx": i, "client": client["id"], "date": str(date),
                            "severity": f["severity"], "rules": ";".join(f["rules"])})
        if deliver:
            sheets_csv = (out_dir / "sheets_rows.csv") if real else None
            where = render.push_sheets(render.sheets_row(rep, ins, f"{name}.md"), sheets_csv,
                                       sheet_id=(client.get("deliver") or {}).get("sheet_id"), tab=mode)
            chat = chat_override or client.get("deliver", {}).get("telegram_chat")
            n = send_report(chat, render.telegram_text(rep, ins),
                            [f for f in rep.get("flags", []) if f["severity"] != "info"], run_id)
            rec["delivered_at"] = dt.datetime.now().isoformat(timespec="seconds")
            log(f"{client['id']}: доставка — Sheets: {where}, Telegram: {n} повідомл."
                + ("" if n else " (немає TG_BOT_TOKEN або chat_id)"))
    except Exception as e:  # noqa: BLE001 — падіння одного клієнта не зупиняє інших
        rec.update(status="error", error=f"{type(e).__name__}: {e}")
        log(f"{client['id']}: ПОМИЛКА {rec['error']}")
    rec["duration_s"] = round(time.time() - t0, 2)
    append_csv(ROOT / ("runs.real.csv" if real else "runs.csv"), RUNS_HEADER, rec)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.environ.get("CLIENTS_CONFIG", "config/clients.yaml"))
    ap.add_argument("--client", action="append", help="id клієнта (можна кілька разів)")
    ap.add_argument("--all-clients", action="store_true")
    ap.add_argument("--date", help="звітна дата YYYY-MM-DD (за замовчуванням — вчора за Києвом)")
    ap.add_argument("--mode", choices=["daily", "weekly"], default="daily")
    ap.add_argument("--no-llm", action="store_true", help="без блоку інсайтів Claude")
    ap.add_argument("--no-deliver", action="store_true", help="не слати в Telegram/Sheets")
    ap.add_argument("--deliver-chat", help="перевизначити Telegram chat_id")
    ap.add_argument("--out", help="тека для звітів")
    ap.add_argument("--payload-out", action="store_true", help="зберегти JSON для Claude у <out>/payloads/")
    ap.add_argument("--insights-file", help="інсайти з Claude Code (JSON за схемою InsightReport), лише з одним --client")
    ap.add_argument("--synthetic", action="store_true", help="сумісність зі старою командою: = config/clients.yaml")
    a = ap.parse_args(argv)

    clients, _ = load_clients(a.config)
    rules = load_rules()
    ids = list(clients) if a.all_clients or not a.client else a.client
    date = dt.date.fromisoformat(a.date) if a.date else \
        dt.datetime.now(ZoneInfo("Europe/Kyiv")).date() - dt.timedelta(days=1)
    real = "real" in a.config
    out_dir = ROOT / (a.out or ("reports/real" if real else "reports"))
    use_llm = not a.no_llm
    log(f"Daily Pulse · {a.mode} · {date} · клієнти: {', '.join(ids)}")
    if a.insights_file and len(ids) != 1:
        ap.error("--insights-file працює з одним --client")
    results = [run_client(clients[i], rules, date, a.mode, use_llm, not a.no_deliver, out_dir, a.deliver_chat, real,
                          a.payload_out, a.insights_file) for i in ids]
    bad = [r for r in results if r["status"] == "error"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
