"""Telegram-бот: фідбек на флаги + команди /daily, /weekly, /why.

    python -m src.bot            # long polling (для прототипу; у продакшні — webhook у Cloud Run)

/daily <client> [YYYY-MM-DD]   — щоденний звіт
/weekly <client> [YYYY-MM-DD]  — тижневий звіт
/why <client> <частина назви кампанії> — 14 днів по кампанії; глибокий розбір — /why у Claude Code з MCP
"""
from __future__ import annotations

import csv
import datetime as dt
import html
import os
import time

import requests

from src.config import ROOT

API = "https://api.telegram.org/bot{token}/{method}"


def call(method, **payload):
    r = requests.post(API.format(token=os.environ["TG_BOT_TOKEN"], method=method), json=payload, timeout=60)
    r.raise_for_status()
    return r.json()


def flag_lookup(run_id: str, idx: int) -> dict:
    for p in (ROOT / "reports" / "flags_index.csv", ROOT / "reports" / "real" / "flags_index.csv"):
        if p.exists():
            with open(p, encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    if row["run_id"] == run_id and int(row["idx"]) == idx:
                        return row
    return {}


def save_feedback(run_id: str, idx: int, answer: str, user: str) -> None:
    info = flag_lookup(run_id, idx)
    p = ROOT / "feedback.csv"
    new = not p.exists()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts", "run_id", "idx", "client", "date", "rules", "answer", "user"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), run_id, idx, info.get("client", ""),
                    info.get("date", ""), info.get("rules", ""), answer, user])


def why(client_id: str, query: str) -> str:
    from src.config import load_clients
    from src.metrics import add_metrics
    from src.normalize import build_fact
    clients, _ = load_clients(os.environ.get("CLIENTS_CONFIG", "config/clients.yaml"))
    c = clients[client_id]
    end = dt.date.today() - dt.timedelta(days=1)
    fact, _ = build_fact(c, end - dt.timedelta(days=13), end)
    df = add_metrics(fact, c)
    hits = df[df["campaign_name"].str.lower().str.contains(query.lower(), regex=False)]
    if hits.empty:
        return "Кампанію не знайдено."
    # кілька збігів — показуємо найбільшу за витратами, решту перелічуємо
    keys = hits.groupby(["platform", "campaign_id", "campaign_name"])["spend"].sum().sort_values(ascending=False)
    plat, cid, name = keys.index[0]
    g = hits[(hits["platform"] == plat) & (hits["campaign_id"] == cid)]
    lines = [f"<b>{html.escape(name)}</b> — 14 днів", "дата | витрати | конв. | CPA | CTR"]
    for r in g.sort_values("date").itertuples():
        lines.append(f"{r.date[5:]} | {r.spend:.0f} | {r.conv:.0f} | {r.cpa:.2f} | {r.ctr:.2f}%")
    if len(keys) > 1:
        others = ", ".join(html.escape(k[2]) for k in keys.index[1:6])
        lines.append(f"\nТакож знайдено: {others} — уточніть назву.")
    lines.append("\nГлибокий розбір з оголошеннями: <code>/why</code> у Claude Code (MCP Meta/Google Ads).")
    return "\n".join(lines)


def handle(update: dict) -> None:
    from src import run as runner
    if "callback_query" in update:
        q = update["callback_query"]
        _, run_id, idx, answer = q["data"].split("|")
        save_feedback(run_id, int(idx), answer, str(q["from"].get("username") or q["from"]["id"]))
        call("answerCallbackQuery", callback_query_id=q["id"], text="Дякую, записав")
        return
    msg = update.get("message") or {}
    text, chat = (msg.get("text") or "").strip(), msg.get("chat", {}).get("id")
    if not text.startswith("/"):
        return
    parts = text.split()
    cmd, args = parts[0].split("@")[0], parts[1:]
    try:
        if cmd in ("/daily", "/weekly") and args:
            date = args[1] if len(args) > 1 else None
            runner.main(["--client", args[0], "--mode", cmd[1:], "--deliver-chat", str(chat)]
                        + (["--date", date] if date else []))
        elif cmd == "/why" and len(args) >= 2:
            call("sendMessage", chat_id=chat, text=why(args[0], " ".join(args[1:])), parse_mode="HTML")
        else:
            call("sendMessage", chat_id=chat, text=__doc__.strip().split("\n\n")[-1])
    except Exception as e:  # noqa: BLE001 — відповідаємо користувачу, а не падаємо
        call("sendMessage", chat_id=chat, text=f"Помилка: {html.escape(str(e))}")


def main():
    offset = None
    while True:
        res = call("getUpdates", timeout=50, offset=offset)
        for u in res.get("result", []):
            offset = u["update_id"] + 1
            handle(u)
        time.sleep(1)


if __name__ == "__main__":
    main()
