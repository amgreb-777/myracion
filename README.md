# Daily Pulse — AI-агент аналітики реклами

Щодня о 09:00 (Київ) збирає Meta Ads + Google Ads + CRM і зводить їх за UTM. Код рахує метрики та
аномалії, Claude пише інсайти та дії, які проходять перевірку чисел. Звіт іде в Telegram (з кнопками
фідбеку) і Google Sheets, а кожен запуск логується в `runs.csv`. Щопонеділка о 09:30 приходить тижневий
звіт: тиждень до тижня, топ/аутсайдери та план бюджету.

```bash
pip install -r requirements.txt && python -m src.run --all-clients --date 2026-12-13 --no-deliver
```

Цей запуск працює на синтетичних даних, без ключів. Звіти з'являться в `reports/`, а лог — у `runs.csv`.

## Архітектура

```
 Meta Ads (MCP / Graph API) ─┐
 Google Ads (MCP / REST)  ───┼─► ingest/* ─► normalize.build_fact ─► metrics ─► anomalies ─► report
 CRM (KeyCRM / CSV)       ───┘     сирі        join за UTM +          CPA, ROAS,   правила +    payload (JSON,
                                   рядки       корекція атрибуції     CTR, pacing  severity     лише числа)
                                                                                                   │
                         ┌─────────────────────────────────────────────────────────────────────────┘
                         ▼
          insights.build_insights ── Claude (structured output) ── валідатор чисел ── 1 retry
                         │
                         ▼
        render (md / html / Telegram)  ─►  deliver: Telegram + кнопки │ Sheets │ runs.csv
                                                         │
                                  bot.py ◄── callback ───┘  → feedback.csv → тижневий звіт
```

Головний принцип: **LLM нічого не рахує**. Усі числа, флаги та пороги походять з коду. Claude отримує
готовий payload і лише пояснює, що сталося. `insights.invalid_numbers` перевіряє кожне число в
його відповіді на наявність у payload (з урахуванням округлень, %, ×100). Якщо знаходиться
невідповідність, запит повторюється один раз з фідбеком. Якщо й повтор невдалий, звіт іде без LLM-блоку.

## Структура

| Шлях | Що це |
|---|---|
| `src/run.py` | CLI: `--client/--all-clients`, `--date`, `--mode daily\|weekly`, `--no-llm`, `--no-deliver`, `--payload-out`, `--insights-file` |
| `src/ingest/{meta,google_ads,crm}.py` | джерела даних: synthetic, Meta MCP-дамп, Meta Graph API, Google Ads REST, KeyCRM, CSV |
| `src/normalize.py` | `fact_daily` (дата × платформа × кампанія) + join CRM за `utm_source/utm_campaign`, корекція неатрибутованого |
| `src/metrics.py` | CTR, CPC, CPM, CPA, ROAS, CR, pacing |
| `src/anomalies.py` | правила детектора (див. нижче), групування сигналів у флаги |
| `src/report.py` | daily/weekly звіт + payload для Claude |
| `src/insights.py` | виклик Claude, pydantic-схема, валідатор чисел, облік токенів/вартості |
| `src/render.py`, `src/deliver.py` | Markdown/HTML/Telegram, Sheets-рядок, відправка |
| `src/bot.py` | Telegram-бот: кнопки фідбеку, `/daily`, `/weekly`, `/why` |
| `src/mcp_crm.py` | MCP-сервер `daily-pulse`: CRM-агрегати, payload звіту, історія кампанії |
| `config/rules.yaml`, `config/clients.yaml` | пороги правил, клієнти (KPI, цілі, бюджети, канали доставки) |
| `prompts/insights_system.md` | системний промпт для інсайтів |
| `.claude/commands/` | `/daily-report`, `/weekly-report`, `/why` для Claude Code |
| `.github/workflows/` | cron daily (09:00 Київ), weekly (пн 09:30), tests |
| `scripts/gen_synthetic.py` | 3 клієнти × 60 днів + 5 вшитих аномалій |
| `scripts/extract_mcp_dump.py` | дістає відповіді Meta Ads MCP з транскрипту Claude Code у `raw/meta/*.json` |
| `reports/` | приклади: `client_a_2026-12-13.md/.html` (daily), `client_a_2026-12-13_weekly.md/.html` |

## Правила аномалій (`config/rules.yaml`)

| Правило | Логіка | warn / crit |
|---|---|---|
| min_volume | менше ніж 1000 показів або 30 кліків → KPI-правила не застосовуються | — |
| spend_jump | spend / медіана 7д − 1; \|Δ\| має бути ≥ 1.5% денних витрат клієнта | ±40% / ±80% |
| zscore | CPA, CTR, CPM, CR проти 14 днів (мін. 7 точок) | 2.5σ / 3.5σ |
| cpa_vs_target | CPA / ціль, від 5 конверсій | ×1.3 / 2 дні поспіль |
| roas_drop | ROAS / середнє 7д, від 20 замовлень | −30% / −50% |
| zero_delivery | ACTIVE, був spend 3 дні, сьогодні 0 | crit |
| tracking_gap | частка неатрибутованих у CRM або розбіжність платформа vs CRM | 20% (35% розбіжність) / 60% |
| creative_fatigue | frequency 7д ≥ 4, CTR −30% при стабільному CPM | info |
| pacing | MTD / бюджет проти частки місяця | ±15% / ±30% |

**Прийомка на синтетиці** (`pytest`, 11 тестів): знайдено **5 з 5** вшитих аномалій клієнта A
(падіння конверсій Prospecting Broad, стрибок CPM і витрат Search Brand, злам UTM, вигорання
Retargeting Video, нульова доставка Retargeting Catalog) і **0** зайвих флагів. У клієнтів B і C
по **1** зайвому флагу, поріг — ≤2.

## Два режими LLM

1. **API** (cron, GitHub Actions) — потрібен `ANTHROPIC_API_KEY` (або `ant auth login` локально).
   Модель `claude-opus-5-5`, effort `medium`, structured output `InsightReport`, server-side fallback
   при refusal. Токени й вартість пишуться в `runs.csv`.
2. **Claude Code** (інтерактивно, без API-ключа) — `/daily-report client_a 2026-12-13`.
   Код зберігає payload (`--payload-out`), Claude Code пише JSON інсайтів, `--insights-file`
   проганяє його через той самий валідатор чисел.

> Прикладові інсайти в `reports/insights/` написані в режимі Claude Code: у середовищі, де збирався
> репозиторій, не було `ANTHROPIC_API_KEY`. Обидва JSON проходять валідатор.

## Джерела даних і MCP

`.mcp.json` підключає три сервери для Claude Code:

- **`daily-pulse`** (`python -m src.mcp_crm`) — `list_clients`, `crm_daily_summary` (лише агрегати,
  без персональних даних), `daily_pulse_payload`, `campaign_history`.
- **`meta-ads`** — Meta Ads MCP (`META_ADS_MCP_URL`). У claude.ai його можна підключити як конектор.
  Дані з нього зберігаються в `raw/meta/<account>.json` (`source: meta_mcp`). Для cron без людини
  використовуйте `source: meta_api` + `META_ACCESS_TOKEN` (Graph API v21.0).
- **`google-ads`** — **ще не підключено**. Варіанти:
  1. MCP: офіційний `googleads/google-ads-mcp` (у `.mcp.json` він уже прописаний як приклад; перевірте
     актуальну команду запуску в його README). Потрібні `GOOGLE_ADS_DEVELOPER_TOKEN`,
     `GOOGLE_PROJECT_ID` та OAuth-креди (`gcloud auth application-default login`).
  2. REST без MCP (його використовує cron): `GOOGLE_ADS_DEVELOPER_TOKEN`, `GOOGLE_ADS_CLIENT_ID`,
     `GOOGLE_ADS_CLIENT_SECRET`, `GOOGLE_ADS_REFRESH_TOKEN`, опційно `GOOGLE_ADS_LOGIN_CUSTOMER_ID`,
     плюс `google_customer_id` у конфігу клієнта.
  Без кредів інгест Google повертає порожньо з попередженням, а звіт будується лише по Meta.
- **CRM** — KeyCRM (`crm: {type: keycrm}`, `KEYCRM_API_KEY`) або CSV-вивантаження. Без CRM
  (`kpi.data: platform`) конверсії/CPA/ROAS беруться з платформ, і звіт прямо про це пише.

### Реальні клієнти

Шаблон лежить у `config/clients.real.example.yaml`. Скопіюйте його в `config/clients.real.yaml` і запускайте так:

```bash
python -m src.run --config config/clients.real.yaml --all-clients --no-deliver
```

Реальні дані (`raw/`, `config/clients.real.yaml`, `reports/real/`, `runs.real.csv`, `feedback.csv`)
лежать у `.gitignore`, бо репозиторій публічний.

## Доставка

- **Telegram**: `TG_BOT_TOKEN` + chat id у `deliver.telegram_chat` клієнта (наприклад, `${TG_CHAT_CLIENT_A}`).
  Під кожним crit/warn флагом є кнопки «корисно / хибна тривога / вже знали». Їх обробляє `python -m src.bot`
  (long polling), він же відповідає на `/daily`, `/weekly`, `/why <client> <кампанія>`.
- **Google Sheets**: `SHEETS_WEBHOOK_URL` — вебхук Apps Script, кожен запуск додає рядок `SHEET_HEADER`.
  Без нього рядки пишуться в `reports/sheets_rows.csv`.

```javascript
// Apps Script → Deploy → Web app (Execute as: me, Access: anyone with link)
function doPost(e) {
  const d = JSON.parse(e.postData.contents);            // {sheet_id, tab: "daily"|"weekly", header, row}
  const ss = SpreadsheetApp.openById(d.sheet_id);
  const sh = ss.getSheetByName(d.tab) || ss.insertSheet(d.tab);
  if (sh.getLastRow() === 0) sh.appendRow(d.header);
  sh.appendRow(d.row);
  return ContentService.createTextOutput("ok");
}
```

## Розклад (GitHub Actions)

`daily.yml` запускається о `0 6,7 * * *` UTC, `weekly.yml` — о `30 6,7 * * 1` UTC. Крок guard пропускає
той запуск, де за Києвом не 09:xx, тож час правильний і взимку, і влітку. Без секрету `CLIENTS_REAL_YAML`
workflow працює на синтетиці. Секрети: `ANTHROPIC_API_KEY`, `TG_BOT_TOKEN`, `TG_CHAT_*`, `SHEET_ID`,
`SHEETS_WEBHOOK_URL`, `META_ACCESS_TOKEN`, `GOOGLE_ADS_*`, `KEYCRM_API_KEY`, `CLIENTS_REAL_YAML`. Звіти
зберігаються як artifact на 30 днів.

## Інструментація

- `runs.csv` — один рядок на клієнта × запуск: `run_id, client, mode, report_date, started_at, duration_s,
  rows_ingested, flags_crit/warn/info, tokens_in/out, cost_usd, llm_status, delivered_at, status, error`.
  Звідси видно вартість на клієнта на місяць, частку запусків без LLM (`skipped/invalid/error`) і час виконання.
- `feedback.csv` + `reports/flags_index.csv` — оцінки флагів з Telegram. Precision правила дорівнює
  `useful / (useful + false_alarm)`. Правила з precision < 50% за 2 тижні — кандидати на підвищення порогу.
  Підсумки йдуть у тижневий звіт (`feedback`).
- Що ще варто відстежувати: час від флагу до дії (з кнопки «вже знали»), стабільність флагів
  (скільки днів поспіль), частку інсайтів, відхилених валідатором.

## Масштабування

- **Новий клієнт** — це блок у `clients.yaml` (KPI, цілі, акаунти, канали) без змін коду. Пороги можна
  перевизначити на рівні клієнта.
- **50+ клієнтів**: інгест паралельно по акаунтах, Message Batches API для інсайтів (−50% вартості,
  звіти до 09:00 вистачає), prompt caching для системного промпту.
- **Сховище**: CSV → Postgres/BigQuery (`fact_daily`, `runs`, `feedback`), Sheets лишається вітриною.
- **Детектор**: після 4–6 тижнів фідбеку — калібрування порогів по precision, сезонність
  (день тижня) у z-score, окремі правила для lead-gen і e-commerce.

## Сценарій Loom (3–4 хв)

1. *(0:00)* Проблема: таргетолог щоранку 30–40 хв зводить кабінети з CRM і все одно пропускає аномалії.
2. *(0:30)* Одна команда → `reports/client_a_2026-12-13.md`: KPI-таблиця, pacing, 5 флагів, блок Claude.
3. *(1:15)* Чому довіряти: числа рахує код, Claude лише пояснює. Показати валідатор:
   вигадане число → retry → звіт без LLM-блоку.
4. *(1:45)* Telegram: повідомлення з кнопками, клік «хибна тривога» → `feedback.csv` → тижневий звіт.
5. *(2:15)* Тижневий звіт: WoW, топ/аутсайдери, план бюджету.
6. *(2:45)* Реальні кабінети Meta через MCP. Google Ads підключається тим самим шаблоном.
7. *(3:15)* `runs.csv`: вартість і час на запуск. Масштабування — новий клієнт = блок YAML.

## Тести

```bash
python scripts/gen_synthetic.py   # детермінований (seed 7), CSV уже в репозиторії
python -m pytest -q
```
