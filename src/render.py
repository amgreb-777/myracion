"""Render: Markdown, HTML, текст для Telegram, рядок для Google Sheets."""
from __future__ import annotations

import csv
import datetime as dt
import html
import json
import os
import re

import requests

from src.anomalies import PLATFORM_UA, flag_text
from src.config import ROOT


def n(x, d=2):
    if x is None:
        return "—"
    if abs(x) >= 1000:
        return f"{x:,.0f}".replace(",", " ")
    if abs(x) >= 100:
        return f"{x:.0f}"
    return f"{x:.{d}f}".rstrip("0").rstrip(".") if "." in f"{x:.{d}f}" else f"{x:.{d}f}"


def dp(x):
    return "—" if x is None else f"{x * 100:+.0f}%".replace("-", "−")


def _date_ua(s: str) -> str:
    return dt.date.fromisoformat(s).strftime("%d.%m.%Y")


def _insights_md(ins) -> list[str]:
    if ins is None:
        return []
    out = ["", "**Інсайти та дії (блок Claude):**", "", ins.summary, ""]
    for i in ins.insights:
        out.append(f"- **{i.title}.** {i.text}")
    if ins.actions:
        out += ["", "Дії:"]
        out += [f"- [{a.priority}] {a.action} — *{a.owner}*" for a in ins.actions]
    if ins.questions_to_client:
        out += ["", "Питання клієнту:"]
        out += [f"- {q}" for q in ins.questions_to_client]
    return out


def _notes_md(rep: dict) -> list[str]:
    return [l for note in rep.get("data_notes") or [] for l in (f"> ⚠️ **{note}**", "")]


def daily_md(rep: dict, ins=None, llm_note: str = "") -> str:
    cur = rep["currency"]
    lines = [f"# {rep['client']} · {_date_ua(rep['date'])} · {cur}", ""] + _notes_md(rep)
    if rep["kpi"]["data"] != "crm":
        lines += ["> CRM не підключена: конверсії, CPA і ROAS — за даними рекламних платформ.", ""]
    lines += ["| Метрика | Вчора | Середнє 7д | Δ |", "|---|---:|---:|---:|"]
    for r in rep["kpi_table"]:
        label = rep["kpi"]["conv_label"] if r["metric"] == "conv" else r["label"]
        lines.append(f"| {label} | {n(r['yesterday'])} | {n(r['avg_7d'])} | {dp(r['delta'])} |")
    p = rep["pacing"]
    if p.get("budget"):
        lines += ["", f"Pacing: MTD {n(p['mtd_spend'])} з {n(p['budget'])} = {p['budget_share_pct']:.1f}% бюджету "
                      f"при {p['month_share_pct']:.1f}% місяця, прогноз на місяць ~{n(p['forecast'])}."]
    lines += ["", f"**Флаги ({len(rep['flags'])}):**", ""]
    lines += [f"- {flag_text(f)}" for f in rep["flags"]] or ["- без аномалій"]
    if ins is not None:
        lines += _insights_md(ins)
    elif llm_note:
        lines += ["", f"> Блок інсайтів Claude не додано: {llm_note}"]
    lines += ["", "<details><summary>Кампанії: вчора vs середнє 7д</summary>", "",
              "| Платформа | Кампанія | Витрати | 7д | Конв. | 7д | CPA | 7д | ROAS | 7д |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in rep["campaigns"]:
        lines.append(f"| {PLATFORM_UA.get(c['platform'], c['platform'])} | {c['campaign']} | {n(c['spend'])} | "
                     f"{n(c['spend_avg_7d'])} | {n(c['conv'], 0)} | {n(c['conv_avg_7d'], 0)} | {n(c['cpa'])} | "
                     f"{n(c['cpa_7d'])} | {n(c['roas'])} | {n(c['roas_7d'])} |")
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def weekly_md(rep: dict, ins=None, llm_note: str = "") -> str:
    t = rep["total"]
    lines = [f"# {rep['client']} · тиждень {rep['period']} · {rep['currency']}", ""] + _notes_md(rep)
    if rep["kpi"]["data"] != "crm":
        lines += ["> CRM не підключена: конверсії, CPA і ROAS — за даними рекламних платформ.", ""]
    lines += [f"Разом: витрати {n(t['spend'])} ({dp(t['spend_wow'])} тиждень до тижня), "
              f"{rep['kpi']['conv_label'][0].lower() + rep['kpi']['conv_label'][1:]} {n(t['conv'])} ({dp(t['conv_wow'])}), "
              f"CPA {n(t['cpa'])} ({dp(t['cpa_wow'])}), ROAS {n(t['roas'])} ({dp(t['roas_wow'])}).", "",
              "## Тиждень до тижня по каналах", "",
              "| Канал | Витрати | WoW | Конв. | WoW | CPA | WoW | ROAS | WoW |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in rep["channels"]:
        lines.append(f"| {PLATFORM_UA.get(c['platform'], c['platform'])} | {n(c['spend'])} | {dp(c['spend_wow'])} | "
                     f"{n(c['conv'])} | {dp(c['conv_wow'])} | {n(c['cpa'])} | {dp(c['cpa_wow'])} | "
                     f"{n(c['roas'])} | {dp(c['roas_wow'])} |")
    for title, key in (("Топ-3 кампанії за ROAS", "top3"), ("Антитоп-3 за ROAS", "bottom3")):
        if rep[key]:
            lines += ["", f"## {title}", "", "| Кампанія | Витрати | ROAS | CPA |", "|---|---:|---:|---:|"]
            lines += [f"| {PLATFORM_UA.get(c['platform'], c['platform'])} «{c['campaign']}» | {n(c['spend'])} | "
                      f"{n(c['roas'])} | {n(c['cpa'])} |" for c in rep[key]]
    lines += ["", "## Флаги за тиждень", ""]
    if rep["flags_week"]:
        lines += [f"- {f['date']} · {f['title']} ({', '.join(f['rules'])})" for f in rep["flags_week"]]
        fb = rep["feedback"]
        lines += ["", f"Фідбек команди: корисно {fb['useful']}, хибна тривога {fb['false_alarm']}, вже знали {fb['knew']}."]
    else:
        lines.append("- без аномалій")
    plan = rep.get("budget_plan")
    if plan:
        lines += ["", "## План бюджету на наступний тиждень", "",
                  f"Щоб закрити місяць у бюджет: ~{n(plan['per_day'])}/день (зараз {n(plan['current_per_day'])}/день), "
                  f"на 7 днів ~{n(plan['next_7d'])}: " +
                  ", ".join(f"{PLATFORM_UA.get(p, p)} {n(v)}" for p, v in plan["by_platform"].items()) + "."]
    if ins is not None:
        lines += _insights_md(ins)
    elif llm_note:
        lines += ["", f"> Блок інсайтів Claude не додано: {llm_note}"]
    return "\n".join(lines) + "\n"


def md_to_html(md: str, title: str) -> str:
    """Мінімальний конвертер під формат наших звітів (без зовнішніх залежностей)."""
    out, table, in_list = [], [], False

    def inline(s):
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        return re.sub(r"\*(.+?)\*", r"<i>\1</i>", s)

    def flush_table():
        nonlocal table
        if table:
            rows = [r for r in table if not re.match(r"^\|[-:| ]+\|$", r)]
            out.append("<table>")
            for i, r in enumerate(rows):
                cells = [c.strip() for c in r.strip("|").split("|")]
                tag = "th" if i == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
            out.append("</table>")
            table = []

    for line in md.splitlines():
        if line.startswith("|"):
            table.append(line)
            continue
        flush_table()
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(line[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if line.startswith("# "):
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("> "):
            out.append(f"<blockquote>{inline(line[2:])}</blockquote>")
        elif line.startswith("<"):
            out.append(line)
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    flush_table()
    if in_list:
        out.append("</ul>")
    css = ("body{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#1d1d1f}"
           "table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #ddd;padding:4px 8px;text-align:right}"
           "td:first-child,th:first-child,td:nth-child(2){text-align:left}th{background:#f5f5f7}"
           "blockquote{color:#555;border-left:3px solid #ccc;margin:8px 0;padding-left:10px}")
    return (f"<!DOCTYPE html><html lang='uk'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{css}</style></head><body>{''.join(out)}</body></html>")


def telegram_text(rep: dict, ins=None) -> str:
    """Стислий HTML для Telegram: KPI-рядок, флаги, інсайти."""
    if rep["mode"] == "weekly":
        t = rep["total"]
        head = (f"<b>{html.escape(rep['client'])}</b> · тиждень {rep['period']}\n"
                f"Витрати {n(t['spend'])} ({dp(t['spend_wow'])}), CPA {n(t['cpa'])} ({dp(t['cpa_wow'])}), "
                f"ROAS {n(t['roas'])} ({dp(t['roas_wow'])})")
    else:
        k = {r["metric"]: r for r in rep["kpi_table"]}
        head = (f"<b>{html.escape(rep['client'])}</b> · {_date_ua(rep['date'])} · {rep['currency']}\n"
                f"Витрати {n(k['spend']['yesterday'])} ({dp(k['spend']['delta'])}), "
                f"CPA {n(k['cpa']['yesterday'])} ({dp(k['cpa']['delta'])}), "
                f"ROAS {n(k['roas']['yesterday'])} ({dp(k['roas']['delta'])})")
    parts = [head] + [f"⚠️ <b>{html.escape(note)}</b>" for note in rep.get("data_notes") or []]
    if rep["mode"] == "daily":
        parts.append(f"\n<b>Флаги ({len(rep['flags'])}):</b>" if rep["flags"] else "\nБез аномалій.")
    if ins is not None:
        parts.append("\n<b>Інсайти:</b>\n" + html.escape(ins.summary))
        parts += [f"• {html.escape(a.action)} — <i>{html.escape(a.owner)}</i>" for a in ins.actions]
    return "\n".join(parts)


SHEET_HEADER = ["date", "client", "mode", "spend", "conv", "revenue", "cpa", "roas", "ctr",
                "flags_crit", "flags_warn", "flags_info", "summary", "report"]


def sheets_row(rep: dict, ins, report_path: str) -> list:
    if rep["mode"] == "daily":
        k = {r["metric"]: r["yesterday"] for r in rep["kpi_table"]}
        sev = [f["severity"] for f in rep["flags"]]
    else:
        k = rep["total"]
        sev = [f["severity"] for f in rep["flags_week"]]
    return [rep["date"], rep["client"], rep["mode"], k.get("spend"), k.get("conv"), k.get("revenue"), k.get("cpa"),
            k.get("roas"), k.get("ctr"), sev.count("crit"), sev.count("warn"), sev.count("info"),
            ins.summary if ins else "", report_path]


def push_sheets(row: list, csv_path=None, sheet_id: str | None = None, tab: str = "runs") -> str:
    """Рядок у Google Sheets через Apps Script webhook (SHEETS_WEBHOOK_URL), інакше — локальний CSV."""
    url = os.environ.get("SHEETS_WEBHOOK_URL")
    if url:
        body = {"sheet_id": sheet_id, "tab": tab, "header": SHEET_HEADER, "row": row}
        r = requests.post(url, data=json.dumps(body, ensure_ascii=False, default=str),
                          headers={"Content-Type": "application/json"}, timeout=30)
        r.raise_for_status()
        return "sheets"
    p = csv_path or ROOT / "reports" / "sheets_rows.csv"
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(SHEET_HEADER)
        w.writerow(row)
    return f"csv:{os.path.relpath(p, ROOT)}"
