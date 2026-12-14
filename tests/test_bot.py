"""Telegram-бот: /why і /help без мережі."""
import datetime as dt

from src import bot


class _FakeDate(dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 14)


def test_why_picks_one_campaign_and_lists_others(monkeypatch):
    monkeypatch.setattr(bot.dt, "date", _FakeDate)
    text = bot.why("client_a", "prospecting")
    rows = [line for line in text.splitlines() if line[:2].isdigit()]
    assert len(rows) == 14  # одна кампанія × 14 днів, без змішування
    assert "Також знайдено" in text
    assert bot.why("client_a", "немає такої") == "Кампанію не знайдено."


def test_help_lists_user_commands(monkeypatch):
    sent = []
    monkeypatch.setattr(bot, "call", lambda method, **kw: sent.append(kw))
    bot.handle({"message": {"text": "/help", "chat": {"id": 1}}})
    assert sent[0]["text"].startswith("/daily") and "python -m" not in sent[0]["text"]
