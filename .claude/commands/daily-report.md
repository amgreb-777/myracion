---
description: Daily Pulse — щоденний звіт по клієнту (інсайти пише Claude Code, числа рахує код)
argument-hint: <client_id> [YYYY-MM-DD] [--real]
allowed-tools: Bash(python -m src.run:*), Read, Write
---
Зроби щоденний звіт Daily Pulse. Аргументи: `$ARGUMENTS` (client_id, дата — за замовчуванням вчора; `--real` → `--config config/clients.real.yaml`).

1. Якщо клієнт на `source: meta_mcp` — спершу онови `raw/meta/<account>.json`: виклич Meta Ads MCP `ads_get_ad_entities` (level=campaign, time_increment="1", останні 45 днів, поля spend, impressions, clicks, inline_link_clicks, frequency, actions, action_values) і збережи рядки у форматі, який читає `src/ingest/meta.py::load_mcp_dump`.
   Якщо в клієнта `google_source: mcp` — виклич Google Ads MCP `search_search`
   (customer_id без дефісів, resource=campaign, fields = `MCP_FIELDS` з `src/ingest/google_ads.py`,
   conditions: `segments.date BETWEEN '<дата−45>' AND '<дата>'`, `campaign.status != 'REMOVED'`)
   і збережи список рядків як є у `raw/google/<customer_id>.json`.
   Якщо відповіді великі — після викликів запусти `python scripts/extract_mcp_dump.py <транскрипт.jsonl>`.
2. Порахуй звіт без LLM і збережи payload:
   `python -m src.run --client <id> --date <дата> --no-deliver --no-llm --payload-out`
3. Прочитай `reports/payloads/<id>_<дата>.json` і `prompts/insights_system.md`. Напиши JSON
   `{summary, insights[], actions[], questions_to_client[]}` строго за правилами промпту:
   лише числа з payload, нічого не перераховувати, одна гіпотеза + дія + власник на кожен crit/warn флаг.
   Збережи у `reports/insights/<id>_<дата>.json`.
4. Збери фінальний звіт (валідатор чисел перевірить JSON; якщо відхилить — виправ і повтори):
   `python -m src.run --client <id> --date <дата> --insights-file reports/insights/<id>_<дата>.json`
5. Покажи користувачу summary, флаги та дії. Не вигадуй чисел.
