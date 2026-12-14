"""Telegram: звіт + окреме повідомлення на кожен crit/warn флаг з кнопками фідбеку.

Кнопки «Корисно» / «Хибна тривога» / «Вже знав» → callback_data fb|<run_id>|<i>|<answer>,
їх ловить src/bot.py і пише у feedback.csv (precision флагів, Частина 3.3).
"""
from __future__ import annotations

import html
import json
import os

import requests

from src.anomalies import flag_text

API = "https://api.telegram.org/bot{token}/{method}"
ANSWERS = [("useful", "👍 Корисно"), ("false_alarm", "🙅 Хибна тривога"), ("knew", "🤷 Вже знав")]


def _call(method: str, **payload):
    token = os.environ["TG_BOT_TOKEN"]
    r = requests.post(API.format(token=token, method=method), json=payload, timeout=30)
    r.raise_for_status()
    return r.json()


def _chunks(text: str, size: int = 4000):
    buf = ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > size:
            yield buf
            buf = ""
        buf += line
    if buf:
        yield buf


def send_report(chat_id: str, text: str, flags: list[dict], run_id: str, max_flags: int = 8) -> int:
    """Повертає кількість надісланих повідомлень. Без TG_BOT_TOKEN / chat_id — нічого не шле."""
    if not (os.environ.get("TG_BOT_TOKEN") and chat_id):
        return 0
    sent = 0
    for part in _chunks(text):
        _call("sendMessage", chat_id=chat_id, text=part, parse_mode="HTML", disable_web_page_preview=True)
        sent += 1
    for i, f in enumerate(flags[:max_flags]):
        kb = {"inline_keyboard": [[{"text": t, "callback_data": f"fb|{run_id}|{i}|{a}"} for a, t in ANSWERS]]}
        _call("sendMessage", chat_id=chat_id, text=html.escape(flag_text(f)), parse_mode="HTML",
              reply_markup=json.dumps(kb))
        sent += 1
    return sent
