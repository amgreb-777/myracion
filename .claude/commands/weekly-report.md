---
description: Daily Pulse — тижневий звіт (WoW, топ/аутсайдери, план бюджету)
argument-hint: <client_id> [YYYY-MM-DD кінця тижня] [--real]
allowed-tools: Bash(python -m src.run:*), Read, Write
---
Зроби тижневий звіт Daily Pulse. Аргументи: `$ARGUMENTS`.

1. Для `meta_mcp`-клієнтів онови дамп Meta, як у `/daily-report` (50 днів).
2. `python -m src.run --client <id> --date <дата> --mode weekly --no-deliver --no-llm --payload-out`
3. Прочитай `reports/payloads/<id>_<дата>_weekly.json` і `prompts/insights_system.md`. Напиши інсайти
   за тиждень: що змінилось WoW і чому, які кампанії масштабувати/різати (з `top`/`bottom`),
   план бюджету — лише з `budget_plan`, відгуки команди — з `feedback`. Збережи в
   `reports/insights/<id>_<дата>_weekly.json`.
4. `python -m src.run --client <id> --date <дата> --mode weekly --insights-file reports/insights/<id>_<дата>_weekly.json`
