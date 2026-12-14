---
description: Daily Pulse — щоденний звіт по клієнту (інсайти пише Claude Code, числа рахує код)
argument-hint: <client_id> [YYYY-MM-DD] [--real]
allowed-tools: Bash(python -m src.run:*), Read, Write
---
Зроби щоденний звіт Daily Pulse. Аргументи: `$ARGUMENTS` (client_id, дата — за замовчуванням вчора; `--real` → `--config config/clients.real.yaml`).

1. Якщо клієнт на `source: meta_mcp` — спершу онови `raw/meta/<account>.json`: виклич Meta Ads MCP `ads_get_ad_entities` (level=campaign, time_increment="1", останні 45 днів, поля spend, impressions, clicks, inline_link_clicks, frequency, actions, action_values) і збережи рядки у форматі, який читає `src/ingest/meta.py::load_mcp_dump`.
   Якщо в клієнта є `ga4_property_id` і задано `GA4_SERVICE_ACCOUNT_JSON` або `GOOGLE_APPLICATION_CREDENTIALS` —
   GA4 пайплайн візьме сам через Data API, MCP не потрібен. Інакше виклич GA4 MCP `run_report` (property_id = `ga4_property_id`,
   date_ranges `[{"start_date": "<дата−45>", "end_date": "<дата>"}]`, limit 100000):
   - для `google_source: ga4` — dimensions `ga4.ADS_DIMS`, metrics `ga4.ADS_METRICS` (`src/ingest/ga4.py`);
     якщо GA4 відмовить через несумісність — два звіти: вартість (advertiserAd*) і конверсії окремо;
   - для `crm: {type: ga4}` — dimensions `ga4.UTM_DIMS`, metrics `ga4.UTM_METRICS`.
   Відповіді збережи як є (JSON-список звітів) у `raw/ga4/<property>_ads.json` і `raw/ga4/<property>_utm.json`.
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
