"""Insight layer: Claude отримує компактний JSON з уже порахованими числами і пише текст.

Guardrails:
  * структурований вихід (Pydantic-схема) — summary, insights[], actions[], questions_to_client[];
  * кожне число в тексті звіряється з вхідним JSON; розбіжність → один повтор з підказкою,
    далі звіт без LLM-блоку + алерт;
  * у промпт ідуть лише агрегати: жодних імен, телефонів, id замовлень.
"""
from __future__ import annotations

import json
import os
import re
import time

from pydantic import BaseModel, Field

from src.config import ROOT

# $ за 1M токенів (input, output) — для runs.csv
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
          "claude-opus-5": (5.0, 25.0), "claude-sonnet-5": (2.0, 10.0)}


class Insight(BaseModel):
    title: str = Field(description="Короткий заголовок інсайту")
    text: str = Field(description="Що сталося і чому (гіпотеза)")


class Action(BaseModel):
    action: str = Field(description="Конкретна дія")
    owner: str = Field(description="Хто виконує: таргетолог Meta, PPC-спеціаліст, акаунт-менеджер, дизайнер, власник")
    priority: str = Field(description="high, medium або low")


class InsightReport(BaseModel):
    summary: str
    insights: list[Insight]
    actions: list[Action]
    questions_to_client: list[str]


# ---------- перевірка чисел ----------
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\.\d{1,2}\.\d{2,4}\b")
_NUM = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")


def _parse(tok: str) -> float:
    return float(re.sub(r"[   ]", "", tok).replace(",", "."))


def _walk_numbers(obj, acc: list[float]):
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        acc.append(float(obj))
    elif isinstance(obj, str):
        for t in _NUM.findall(_DATE.sub(" ", obj)):
            acc.append(_parse(t))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _walk_numbers(k, acc)
            _walk_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _walk_numbers(v, acc)


def allowed_numbers(payload: dict) -> set[float]:
    nums: list[float] = []
    _walk_numbers(payload, nums)
    allowed = set()
    for a in nums:
        for v in (a, abs(a), a * 100, abs(a) * 100):
            for d in (0, 1, 2):
                allowed.add(round(v, d))
    return allowed


def invalid_numbers(text_obj, payload: dict, small_ok: int = 10) -> list[str]:
    allowed = allowed_numbers(payload)
    text = json.dumps(text_obj, ensure_ascii=False) if not isinstance(text_obj, str) else text_obj
    text = _DATE.sub(" ", text)
    bad = []
    for tok in _NUM.findall(text):
        v = _parse(tok)
        if v.is_integer() and v <= small_ok:
            continue  # «3 дні», «2 кампанії», «1 дія»
        if round(v, 2) not in allowed:
            bad.append(tok)
    return bad


# ---------- виклик Claude ----------
def build_insights(payload: dict, llm_cfg: dict) -> tuple[InsightReport | None, dict]:
    """Повертає (звіт або None, meta для runs.csv)."""
    meta = {"model": llm_cfg.get("model", "claude-opus-5-5"), "tokens_in": 0, "tokens_out": 0,
            "cost_usd": 0.0, "llm_status": "skipped", "llm_error": ""}
    if os.environ.get("NO_LLM"):
        meta["llm_error"] = "NO_LLM"
        return None, meta
    try:
        import anthropic
        client = anthropic.Anthropic()
    except Exception as e:  # немає ключа / профілю
        meta["llm_error"] = f"клієнт Anthropic недоступний: {e}"
        return None, meta

    system = (ROOT / "prompts" / "insights_system.md").read_text(encoding="utf-8")
    messages = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    t0 = time.time()
    for attempt in range(2):
        try:
            resp = client.beta.messages.parse(
                model=meta["model"],
                max_tokens=int(llm_cfg.get("max_tokens", 16000)),
                system=system,
                messages=messages,
                output_format=InsightReport,
                output_config={"effort": llm_cfg.get("effort", "medium")},
                # при відмові класифікатора запит автоматично повторюється на fallback-моделі
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APIConnectionError as e:
            meta.update(llm_status="error", llm_error=f"з'єднання: {e}")
            return None, meta
        except anthropic.APIStatusError as e:
            meta.update(llm_status="error", llm_error=f"API {e.status_code}: {e.message}")
            return None, meta
        except TypeError as e:  # SDK не знайшов ні ключа, ні профілю `ant auth login`
            meta.update(llm_status="skipped", llm_error="немає облікових даних Anthropic (ANTHROPIC_API_KEY або `ant auth login`)")
            return None, meta
        u = resp.usage
        meta["tokens_in"] += u.input_tokens + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0)
        meta["tokens_out"] += u.output_tokens
        if resp.stop_reason == "refusal":
            meta.update(llm_status="refusal", llm_error="модель відмовилась відповідати")
            break
        out = resp.parsed_output
        if out is None:
            meta.update(llm_status="error", llm_error=f"не вдалося розібрати відповідь (stop_reason={resp.stop_reason})")
            break
        bad = invalid_numbers(out.model_dump(), payload)
        if not bad:
            meta["llm_status"] = "ok"
            _cost(meta)
            meta["llm_seconds"] = round(time.time() - t0, 1)
            return out, meta
        meta.update(llm_status="numbers_mismatch", llm_error=f"числа не з вхідних даних: {', '.join(bad[:10])}")
        messages = messages + [
            {"role": "assistant", "content": out.model_dump_json()},
            {"role": "user", "content": f"У тексті є числа, яких немає у вхідному JSON: {', '.join(bad[:20])}. "
                                        "Перепиши відповідь, використовуючи лише числа з JSON."},
        ]
    _cost(meta)
    return None, meta


def _cost(meta: dict) -> None:
    pin, pout = PRICES.get(meta["model"], (4.0, 20.0))
    meta["cost_usd"] = round(meta["tokens_in"] / 1e6 * pin + meta["tokens_out"] / 1e6 * pout, 4)


def load_insights_file(path, payload: dict) -> tuple[InsightReport | None, dict]:
    """Інсайти, написані в Claude Code (/daily-report), — з тією самою перевіркою чисел."""
    import pathlib
    meta = {"model": "claude-code", "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
            "llm_status": "claude_code", "llm_error": ""}
    out = InsightReport.model_validate_json(pathlib.Path(path).read_text(encoding="utf-8"))
    bad = invalid_numbers(out.model_dump(), payload)
    if bad:
        meta.update(llm_status="numbers_mismatch", llm_error=f"числа не з вхідних даних: {', '.join(bad[:10])}")
        return None, meta
    return out, meta
