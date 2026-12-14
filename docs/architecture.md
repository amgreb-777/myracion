# Daily Pulse — архітектура

Daily Pulse — агент щоденної аналітики реклами. Щоранку він зводить витрати з рекламних кабінетів
(Meta, Google) і конверсії з CRM або GA4, рахує метрики, шукає аномалії за правилами і надсилає
команді звіт: що сталося, чому і що робити.

Головний принцип: **числа рахує код, Claude лише пояснює**. Модель отримує готовий JSON з
порахованими метриками й флагами і пише текст. Валідатор звіряє кожне число в її відповіді з цим JSON.

```
                 ┌──────────────── ДЖЕРЕЛА ────────────────┐
 Meta Ads ───────┤ MCP-конектор claude.ai  │ Graph API v21  │
 Google Ads ─────┤ GA4 MCP (run_report)    │ Ads API REST   │──► ingest/*  ──► сирі рядки (дата × кампанія)
 Конверсії ──────┤ CRM: KeyCRM / CSV       │ GA4 (UTM)      │
                 └─────────────────────────────────────────┘
                                   │
                                   ▼
   normalize.build_fact ─ join реклама ↔ конверсії за utm_campaign, корекція атрибуції ─► fact_daily
                                   │
                                   ▼
   metrics ─► anomalies (правила config/rules.yaml) ─► report.daily / report.weekly ─► payload JSON
                                                                                         │
                                   ┌─────────────────────────────────────────────────────┘
                                   ▼
   insights: Claude (structured output) ─► валідатор чисел ─► 1 повтор ─► або звіт без блоку Claude
                                   │
                                   ▼
   render: Markdown / HTML / Telegram / рядок Sheets ─► deliver ─► runs.csv
                                   │
                     Telegram ◄────┘ ── кнопки під флагами ─► bot.py ─► feedback.csv ─► тижневий звіт
```

## 1. Дані

### Джерела

| Що | Звідки | Гранулярність | Поля | Як потрапляє в систему |
|---|---|---|---|---|
| Витрати Meta | Meta Ads (Facebook/Instagram) | день × кампанія | spend, impressions, clicks, inline_link_clicks, reach, frequency, actions, action_values, status, daily_budget | MCP-конектор → дамп `raw/meta/<account>.json`, або Graph API напряму |
| Витрати Google | Google Ads через зв'язку з GA4 | день × кампанія | advertiserAdCost, advertiserAdImpressions, advertiserAdClicks, ecommercePurchases, keyEvents, purchaseRevenue | GA4 Data API `runReport` (cron) або GA4 MCP (Claude Code) → `raw/ga4/<property>_ads.json` |
| Конверсії (варіант 1) | CRM: KeyCRM API або CSV-вивантаження | замовлення / лід | created_at, status, total, utm_source, utm_medium, utm_campaign | KeyCRM REST або файл |
| Конверсії (варіант 2) | GA4 як «CRM» | день × source/medium/campaign | sessionSource, sessionMedium, sessionCampaignName, sessionDefaultChannelGroup, покупки, дохід | GA4 Data API або GA4 MCP → `raw/ga4/<property>_utm.json` |
| Налаштування клієнта | `config/clients*.yaml` | клієнт | акаунти, валюта, KPI (замовлення або ліди), цілі CPA/ROAS, місячний бюджет, канали доставки | файл у репозиторії; реальний — у `.gitignore` або секреті CI |
| Пороги | `config/rules.yaml` | — | пороги 9 правил | файл у репозиторії, змінюється через PR |
| Фідбек | Telegram-кнопки | флаг | run_id, правило, відповідь, хто, коли | `feedback.csv` |

Вікно даних — 45 днів до звітної дати: потрібні 14 днів історії для z-score, 7 днів для медіан, а
також дані з початку місяця для pacing.

Персональні дані не виходять за межі інгесту: з CRM беруться лише дата, статус, сума і UTM. У
payload для Claude потрапляють тільки агрегати.

### Внутрішні таблиці

- **`fact_daily`** — головна таблиця, одна строка на «дата × платформа × кампанія»:
  `date, client, platform, campaign_id, campaign_name, status, daily_budget, spend, impressions,
  clicks, reach, frequency, frequency_7d, platform_conv, platform_value, crm_leads, crm_orders,
  crm_revenue, currency`. `platform_*` — конверсії за пікселем або тегом, `crm_*` — за CRM/GA4 після join.
- **`attribution_daily`** — по днях: скільки платних замовлень і лідів, частка без кампанії
  (`unattr_*`), розподіл по платформах, коефіцієнт корекції.
- **Звіт (`rep`)** — словник: KPI-таблиця (вчора проти середнього за 7 днів), pacing, флаги,
  контекст кампаній, для тижневого звіту ще WoW по каналах, топ-3 і антитоп-3 кампаній і підсумки фідбеку.
- **Payload для Claude** — той самий звіт без службових полів, лише числа й назви кампаній.

### Що виходить на виході

| Файл | Що в ньому |
|---|---|
| `reports/<client>_<date>.md/.html`, `…_weekly.md/.html` | звіт для людей |
| `reports/payloads/*.json`, `reports/insights/*.json` | вхід і вихід Claude (режим Claude Code) |
| `reports/flags_index.csv` | усі флаги з `run_id` — щоб зіставити натиснуті кнопки з правилами |
| `runs.csv` | журнал запусків: час, рядки, флаги crit/warn/info, токени, вартість, статус LLM і доставки |
| `feedback.csv` | оцінки флагів з Telegram |
| `reports/sheets_rows.csv` або Google Sheets | рядок на запуск для вітрини |

## 2. API і MCP

| Інтеграція | Тип | Для чого | Авторизація | Хто викликає |
|---|---|---|---|---|
| **Meta Ads MCP** | конектор claude.ai | кампанії й метрики по днях (`ads_get_ad_entities`, `ads_get_ad_accounts`) | OAuth Meta у claude.ai | Claude Code у `/daily-report` |
| **Meta Graph API v21** | REST | те саме без людини (`/insights`, level=campaign, time_increment=1) | `META_ACCESS_TOKEN` (system user) | `src/ingest/meta.py` у cron |
| **GA4 MCP** (`analytics-mcp`, Google) | MCP: локально stdio або Cloud Run як конектор | `run_report`: витрати Google Ads і конверсії за UTM | Google OAuth, scope `analytics.readonly` | Claude Code у `/daily-report` |
| **GA4 Data API v1beta** | REST `runReport` | те саме, що GA4 MCP, але без Claude: для cron; пагінація, вартість і конверсії окремими запитами | сервісний акаунт (Viewer у GA4): JSON-ключ `GA4_SERVICE_ACCOUNT_JSON` або без ключа через Workload Identity Federation з GitHub Actions | `src/ingest/ga4.py` у cron |
| **Google Ads API v26** | REST `searchStream` | альтернатива GA4 для витрат Google | developer token + OAuth refresh token | `src/ingest/google_ads.py` |
| **Google Ads MCP** | MCP | ще одна альтернатива (дамп `raw/google/*.json`) | OAuth | Claude Code |
| **KeyCRM API** | REST | замовлення й ліди з UTM | `KEYCRM_API_KEY` | `src/ingest/crm.py` |
| **daily-pulse MCP** (власний) | MCP stdio (`python -m src.mcp_crm`) | `list_clients`, `crm_daily_summary` (агрегати без ПД), `daily_pulse_payload`, `campaign_history` | — (локальний процес) | Claude Code, будь-який MCP-клієнт |
| **Claude API** | Messages API, `messages.parse` | інсайти: summary, гіпотези, дії з відповідальним, питання клієнту | `ANTHROPIC_API_KEY` або `ant auth login` | `src/insights.py` у cron |
| **Telegram Bot API** | REST | звіт, флаги з кнопками, команди бота | `TG_BOT_TOKEN` | `src/deliver.py`, `src/bot.py` |
| **Google Sheets** | вебхук Apps Script | рядок на запуск | `SHEETS_WEBHOOK_URL` | `src/render.py::push_sheets` |
| **claude.ai Artifacts** | MCP `claude-artifacts` | дашборд з тими самими числами | сесія claude.ai | Claude Code + `scripts/export_dashboard.py` |

Параметри виклику Claude: модель `claude-opus-5-5`, effort `medium`, `max_tokens` 16000, вихід за
схемою `InsightReport` (pydantic), серверний fallback на іншу модель, якщо класифікатор відмовить
(`server-side-fallback-2026-07-01`). Системний промпт лежить у `prompts/insights_system.md`.

## 3. Логіка обробки

Точка входу — `src/run.py::run_client`. Кроки для одного клієнта:

1. **Ingest** (`src/ingest/*`). Кожне джерело повертає DataFrame в одному форматі. Вибір джерела
   задає конфіг клієнта: `source` (synthetic, meta_mcp, meta_api), `google_source` (ga4, mcp, api),
   `crm.type` (keycrm, csv, ga4), `ga4_source` (api, mcp; за замовчуванням api, якщо є облікові дані). Якщо джерела немає, інгест повертає порожню таблицю з
   попередженням, і звіт будується з того, що є. Синтетичні дампи GA4 позначені `_synthetic`, і
   звіт показує банер ⚠️.
2. **Normalize** (`normalize.build_fact`). Конверсії прив'язуються до кампаній: `utm_source` →
   платформа, `utm_campaign` = id кампанії, або нормалізована назва як запасний варіант. Платні
   конверсії без кампанії йдуть у кошик «без атрибуції». **Корекція атрибуції:** якщо в якийсь день
   частка «без атрибуції» стрибає (зламався UTM), CRM-метрики кампаній множаться на
   `(1 − u_base) / (1 − u_day)` (від 1 до 3), де `u_base` — медіана за 7 днів. Тоді злам UTM не
   виглядає як «падіння CR у всіх кампаніях», а ловиться окремим правилом.
3. **Metrics** (`metrics.py`). CTR, CPC, CPM, CR, CPA = spend / конверсії, ROAS = дохід / spend,
   pacing = витрати з початку місяця проти частки місяця, що минула, і прогноз на кінець місяця.
   Базу конверсій задає `kpi.data`: `crm` (CRM або GA4) чи `platform` (піксель).
4. **Anomalies** (`anomalies.py`, пороги в `config/rules.yaml`). Кожне правило дає сигнали з
   severity (crit, warn, info), а `group_flags` склеює сигнали однієї кампанії в один флаг з
   кількістю днів поспіль.

   | Правило | Коли спрацьовує |
   |---|---|
   | min_volume | менше ніж 1000 показів або 30 кліків → KPI-правила для кампанії вимикаються (захист від шуму) |
   | spend_jump | витрати проти медіани за 7 днів: ±40% warn, ±80% crit, якщо різниця ≥ 1.5% денних витрат клієнта |
   | zscore | CPA, CTR, CPM, CR проти 14 днів: 2.5σ warn, 3.5σ crit |
   | cpa_vs_target | CPA > ціль × 1.3; crit, якщо 2 дні поспіль (від 5 конверсій) |
   | roas_drop | ROAS проти середнього за 7 днів: −30% warn, −50% crit (від 20 замовлень) |
   | zero_delivery | активна кампанія витрачала 3 дні, а вчора 0 → crit |
   | tracking_gap | частка без UTM > 20%, розбіжність платформа vs CRM > 35%, crit від 60% |
   | creative_fatigue | frequency за 7 днів ≥ 4 і CTR −30% при стабільному CPM → info |
   | pacing | відхилення від плану бюджету: ±15% warn, ±30% crit |

5. **Report** (`report.py`). Щоденний звіт: KPI вчора проти середнього за 7 днів, pacing, флаги,
   контекст 12 найбільших кампаній. Тижневий звіт: тиждень до тижня по каналах, топ-3 і антитоп-3
   кампаній (без перетину), флаги за тиждень, точність правил з фідбеку, план бюджету до кінця місяця.
6. **Insights** (`insights.py`). Payload іде в Claude, відповідь приходить за схемою
   `{summary, insights[], actions[{action, owner, priority}], questions_to_client[]}`.
   `invalid_numbers` витягує кожне число з тексту і шукає його в payload з урахуванням округлень,
   відсотків і ×100; дати й дрібні числа до 10 пропускаються. Якщо знайдено чуже число — один повтор
   з переліком помилок. Якщо й повтор невдалий, звіт іде без блоку Claude, а запуск отримує
   `llm_status=numbers_mismatch` і статус `alert`. Без ключа API звіт будується без блоку
   (`skipped`), пайплайн не падає.
7. **Render** (`render.py`). Markdown → HTML, текст для Telegram (до 4000 символів на повідомлення), рядок Sheets.
8. **Deliver** (`deliver.py`). Звіт у чат клієнта. Кожен crit/warn флаг (до 8) — окремим
   повідомленням з кнопками «корисно / хибна тривога / вже знали» (`callback_data = fb|run_id|idx|answer`).
   Потім рядок у Sheets.
9. **Журнал.** Рядок у `runs.csv` (або `runs.real.csv` для реальних клієнтів), флаги в `flags_index.csv`.

**Петля фідбеку.** `bot.py` ловить натискання кнопок і пише `feedback.csv`. Тижневий звіт рахує
точність кожного правила: `useful / (useful + false_alarm)`. Правила з точністю нижче 50% за два
тижні — кандидати на підвищення порогу в `rules.yaml`.

Без LLM один клієнт обробляється менш ніж за секунду: близько 400 рядків за 45 днів.

## 4. Де живе агент

Агент — це не один сервіс, а Python-пакет `src/`, який запускається в кількох місцях. Стану між
запусками немає, крім CSV-журналів і дампів.

| Середовище | Що там працює | Статус |
|---|---|---|
| **GitHub Actions** (`.github/workflows/daily.yml`, `weekly.yml`) | щоденний і тижневий cron: `python -m src.run --all-clients`; звіти зберігаються як artifact на 30 днів | працює на синтетиці; для реальних клієнтів потрібні секрети |
| **Claude Code** (локально або хмарна сесія claude.ai/code) | `/daily-report`, `/weekly-report`, `/why`: Claude сам тягне дані через MCP-конектори, запускає пайплайн і пише інсайти без API-ключа | працює з реальними кабінетами Meta |
| **Процес бота** (`python -m src.bot`, long polling) | кнопки фідбеку, `/daily`, `/weekly`, `/why` | код готовий і перевірений на моках; потрібен постійно ввімкнений хост (VPS, Cloud Run з min-instances 1, Railway тощо) і `TG_BOT_TOKEN` |
| **MCP-сервер daily-pulse** | stdio-процес, який Claude Code запускає з `.mcp.json` | працює |
| **GA4 MCP на Cloud Run** | `analytics-mcp` з Google OAuth як custom connector claude.ai | інструкція в `docs/ga4-mcp-cloud-run.md`, ще не розгорнутий |
| **Дашборд-артефакт claude.ai** | KPI, кампанії, флаги, канали, pacing, інсайти, журнал і стан підсистем | опублікований; дані оновлюються `export_dashboard.py` + запис у артефакт з сесії Claude |

Секрети живуть у GitHub Secrets (cron) або у змінних середовища хоста бота. Реальний конфіг
клієнтів передається секретом `CLIENTS_REAL_YAML`, бо репозиторій публічний.

## 5. Як викликається

### Автоматично

- **09:00 за Києвом щодня** — `daily.yml`. Cron стоїть на 06:00 і 07:00 UTC, а крок guard пропускає
  той запуск, де за Києвом не 09:xx, тож час правильний і взимку, і влітку.
- **Понеділок 09:30** — `weekly.yml`, той самий механізм.
- Ручний запуск з GitHub: Actions → workflow → Run workflow (можна вказати дату).

### Вручну

```bash
python -m src.run --client client_a --date 2026-12-13                 # щоденний звіт з доставкою
python -m src.run --all-clients --mode weekly --no-deliver            # тижневий, без відправки
python -m src.run --config config/clients.real.yaml --all-clients     # реальні клієнти
```

Корисні прапорці: `--no-llm`, `--no-deliver`, `--deliver-chat`, `--out`, `--payload-out`, `--insights-file`.

### З Claude Code

| Команда | Що відбувається |
|---|---|
| `/daily-report client_a 2026-12-13 [--real]` | Meta MCP і GA4 MCP → дампи в `raw/` → `run --no-llm --payload-out` → Claude пише інсайти → `run --insights-file` проганяє їх через валідатор |
| `/weekly-report <client>` | те саме для тижневого звіту |
| `/why <client> <кампанія>` | розбір однієї кампанії: історія за 14 днів, які правила спрацювали, гіпотези |

### З Telegram

| Команда | Відповідь |
|---|---|
| `/daily <client> [дата]` | бот запускає пайплайн і надсилає щоденний звіт у цей чат |
| `/weekly <client> [дата]` | те саме для тижневого звіту |
| `/why <client> <частина назви кампанії>` | історія кампанії й флаги; якщо збігів кілька — найбільша за витратами плюс список інших |
| кнопка під флагом | запис у `feedback.csv` і спливне «Дякую, записав» |

### Через MCP (будь-який MCP-клієнт)

`daily_pulse_payload(client_id, date, mode)` повертає той самий JSON, який бачить Claude в cron.
Через нього звіт можна вбудувати в іншого агента без доступу до кабінетів.

## 6. Відомі обмеження і наступні кроки

- **GA4 у cron** читається напряму через Data API. Потрібно один раз створити сервісний акаунт, дати
  йому роль Viewer у GA4 і дати GitHub Actions доступ: ключ у секреті `GA4_SERVICE_ACCOUNT_JSON` або
  Workload Identity Federation без ключа (змінні `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`; кроки — у README).
  Перевірено на імітованих відповідях API; на реальному property — після появи ключа.
- **Meta у cron** потребує `META_ACCESS_TOKEN` system user і `source: meta_api`. MCP-конектор
  працює лише всередині сесії Claude.
- **Бот** потребує постійного хоста.
- **Масштаб 50+ клієнтів:** паралельний інгест, Message Batches API для інсайтів (−50% вартості,
  до 09:00 вистачає часу), prompt caching системного промпту, Postgres або BigQuery замість CSV
  (`fact_daily`, `runs`, `feedback`), Sheets лишається вітриною.
- **Детектор:** через 4–6 тижнів фідбеку — калібрування порогів за точністю правил, сезонність
  дня тижня в z-score, окремі профілі правил для e-commerce і lead-gen.
