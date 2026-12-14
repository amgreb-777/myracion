"""MCP-сервер Daily Pulse: CRM-агрегати + готові payload'и звітів для Claude Code.

Запуск (stdio, його піднімає Claude Code за .mcp.json):
    python -m src.mcp_crm
    DAILY_PULSE_CONFIG=config/clients.real.yaml python -m src.mcp_crm

Інструменти віддають ЛИШЕ агрегати (дата × utm_source × utm_campaign): жодних імен,
телефонів, email — персональні дані з CRM за межі процесу не виходять.
"""
from __future__ import annotations

import datetime as dt
import json
import os

from src import report
from src.anomalies import complete_days
from src.config import load_clients, load_rules
from src.ingest import crm
from src.metrics import add_metrics
from src.normalize import build_fact

CONFIG = os.environ.get("DAILY_PULSE_CONFIG", "config/clients.yaml")

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

server = _Server("daily-pulse-crm")


def _client(client_id: str) -> dict:
    clients, _ = load_clients(CONFIG)
    if client_id not in clients:
        raise ValueError(f"невідомий клієнт {client_id!r}; є: {', '.join(clients)}")
    return clients[client_id]


def _date(s: str | None) -> dt.date:
    return dt.date.fromisoformat(s) if s else dt.date.today() - dt.timedelta(days=1)


@server.tool()
def list_clients() -> str:
    """Клієнти з конфігу: id, назва, валюта, KPI, цілі."""
    clients, _ = load_clients(CONFIG)
    return json.dumps({k: {"name": c.get("name"), "currency": c.get("currency"), "kpi": c.get("kpi"),
                           "targets": c.get("targets")} for k, c in clients.items()}, ensure_ascii=False)


@server.tool()
def crm_daily_summary(client_id: str, since: str, until: str) -> str:
    """Замовлення/ліди з CRM, агреговані за дата × utm_source × utm_campaign (без персональних даних).
    Дати — YYYY-MM-DD. Порожній utm_campaign = неатрибутовано."""
    c = _client(client_id)
    orders, leads = crm.load(c, dt.date.fromisoformat(since), dt.date.fromisoformat(until))
    out = {}
    for name, df in (("orders", orders), ("leads", leads)):
        if df.empty:
            out[name] = []
            continue
        df = df.copy()
        if "n" not in df.columns:  # CRM: рядок = подія; GA4 вже агрегований
            df["n"] = 1
        agg = {"n": "sum"} | ({"total": "sum"} if name == "orders" else {})
        g = df.groupby(["date", "utm_source", "utm_campaign"], dropna=False).agg(agg).reset_index()
        out[name] = g.to_dict(orient="records")
    return json.dumps(out, ensure_ascii=False, default=str)


@server.tool()
def daily_pulse_payload(client_id: str, date: str | None = None, mode: str = "daily") -> str:
    """Порахований звіт (KPI, флаги аномалій, кампанії, pacing) у тому вигляді, який
    отримує Claude для інсайтів. mode: daily | weekly. date за замовчуванням — вчора."""
    c, rules, d = _client(client_id), load_rules(), _date(date)
    fact, att = build_fact(c, d - dt.timedelta(days=45 if mode == "daily" else 50), d)
    if fact.empty:
        return json.dumps({"error": "немає даних за період"}, ensure_ascii=False)
    df = add_metrics(complete_days(fact), c)
    rep = report.daily(df, att, d, c, rules) if mode == "daily" else report.weekly(df, att, d, c, rules)
    return json.dumps(report.llm_payload(rep), ensure_ascii=False, default=str)


@server.tool()
def campaign_history(client_id: str, campaign: str, date: str | None = None, days: int = 14) -> str:
    """Денна історія кампанії (пошук за id або частиною назви) — для /why."""
    c, d = _client(client_id), _date(date)
    fact, _ = build_fact(c, d - dt.timedelta(days=days + 1), d)
    df = add_metrics(complete_days(fact), c)
    m = df[(df["campaign_id"].astype(str) == campaign) |
           df["campaign_name"].str.contains(campaign, case=False, regex=False)]
    cols = [x for x in ["date", "platform", "campaign_name", "spend", "impressions", "clicks", "conv", "revenue",
                        "ctr", "cpm", "cpa", "roas", "frequency_7d"] if x in m.columns]
    return m[cols].tail(days * max(1, m["campaign_id"].nunique())).round(2).to_json(orient="records",
                                                                                     force_ascii=False)


if __name__ == "__main__":
    server.run()
