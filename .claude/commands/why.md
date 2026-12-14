---
description: Daily Pulse — розбір «чому» по конкретній кампанії
argument-hint: <client_id> <campaign id або частина назви> [YYYY-MM-DD]
allowed-tools: mcp__daily-pulse__campaign_history, mcp__daily-pulse__daily_pulse_payload, mcp__daily-pulse__crm_daily_summary
---
Поясни, що сталося з кампанією: `$ARGUMENTS`.

1. `campaign_history` (14 днів) — динаміка spend, CPM, CTR, CPA, ROAS, frequency.
2. `daily_pulse_payload` — які флаги спрацювали на дату і з якими порогами.
3. Якщо є CRM — `crm_daily_summary` по цій кампанії: чи не просіла UTM-атрибуція.
4. Відповідь: 2–4 речення «що змінилось → найімовірніша причина → що перевірити/зробити».
   Використовуй лише числа з відповідей інструментів; якщо даних не вистачає — так і скажи.
