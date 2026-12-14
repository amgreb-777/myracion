# Daily Pulse — AI-агент аналітики реклами

Щодня о 09:00 (Київ) збирає Meta Ads + Google Ads (через GA4) + CRM/GA4 і зводить їх за UTM. Код рахує метрики та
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
 GA4 / Google Ads (MCP)   ───┼─► ingest/* ─► normalize.build_fact ─► metrics ─► anomalies ─► report
 CRM (KeyCRM / CSV / GA4) ───┘     сирі        join за UTM +          CPA, ROAS,   правила +    payload (JSON,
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

Детально: дані, API і MCP, логіка обробки, де живе агент і як він викликається — [docs/architecture.md](docs/architecture.md).

## Структура

| Шлях | Що це |
|---|---|
| `src/run.py` | CLI: `--client/--all-clients`, `--date`, `--mode daily\|weekly`, `--no-llm`, `--no-deliver`, `--payload-out`, `--insights-file` |
| `src/ingest/{meta,google_ads,ga4,crm}.py` | джерела даних: synthetic, Meta MCP-дамп, Meta Graph API, GA4 Data API або MCP-дамп, Google Ads MCP/REST, KeyCRM, CSV |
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

`.mcp.json` підключає два сервери для Claude Code:

- **`daily-pulse`** (`python -m src.mcp_crm`) — `list_clients`, `crm_daily_summary` (лише агрегати,
  без персональних даних), `daily_pulse_payload`, `campaign_history`.
- **`analytics-mcp`** — офіційний [GA4 MCP](https://github.com/googleanalytics/google-analytics-mcp)
  (`pipx run analytics-mcp`, ADC зі scope `analytics.readonly`). Якщо GA4 уже підключений як
  конектор claude.ai, цей запис не потрібен.

**Meta Ads** підключається як конектор claude.ai (Settings → Connectors). Claude Code бачить його
автоматично, тож у `.mcp.json` його немає. Дані з нього зберігаються в `raw/meta/<account>.json`
(`source: meta_mcp`). Для cron без людини використовуйте `source: meta_api` + `META_ACCESS_TOKEN`
(Graph API v21.0).

### GA4 замість Google Ads MCP

GA4 закриває дві задачі одразу (`src/ingest/ga4.py`):

1. **Google Ads** (`google_source: ga4`). Через зв'язку GA4 ↔ Google Ads звіт `run_report` віддає
   вартість, покази й кліки по кампаніях: `sessionGoogleAdsCampaign*` × `advertiserAdCost /
   advertiserAdImpressions / advertiserAdClicks`, плюс `ecommercePurchases`, `keyEvents` і
   `purchaseRevenue` як конверсії платформи. Дамп лежить у `raw/ga4/<property>_ads.json`.
   Потрібна активна зв'язка з Google Ads в адмінці GA4 (Product links → Google Ads).
   Без неї `advertiserAd*` будуть нульові.
2. **Атрибуція за UTM замість CRM** (`crm: {type: ga4}`). Звіт за `sessionSource / sessionMedium /
   sessionCampaignName / sessionDefaultChannelGroup` дає покупки, ключові події й дохід. Платним
   вважається лише трафік каналів Paid* / Display / Cross-network (або medium cpc/paid). Органіка
   й direct ідуть як «без UTM». Конверсії зводяться з кампаніями Meta і Google так само, як
   замовлення CRM: за id або назвою кампанії в `utm_campaign`. Дамп лежить у `raw/ga4/<property>_utm.json`.
   З `kpi.data: crm` CPA і ROAS рахуються за GA4, а не за пікселем. Правило `tracking_gap` тоді
   ловить розбіжність «піксель Meta vs GA4» і злам UTM.

Конфіг клієнта:

```yaml
ga4_property_id: "<GA4 property id>"
google_source: ga4
crm: { type: ga4 }
kpi: { basis: orders, data: platform }   # → data: crm, коли переконаєтесь, що UTM у Meta проставлені
```

`/daily-report` сам викликає `run_report` і зберігає дампи. Великі відповіді можна витягти з
транскрипту: `python scripts/extract_mcp_dump.py <транскрипт.jsonl>` (Meta, Google Ads і GA4).

**GA4 Data API напряму (для cron, без Claude і MCP).** `src/ingest/ga4.py` робить ті самі звіти через
`runReport` (`ga4_source: api`, або авто, якщо задані облікові дані) і кешує відповіді в ті самі `raw/ga4/*.json`.
Якщо API недоступний, а дамп є, береться дамп. Доступ для cron — один з двох варіантів.

**Варіант А: JSON-ключ сервісного акаунта** (простіше).

1. Google Cloud Console → APIs & Services → увімкнути **Google Analytics Data API**.
2. IAM → Service Accounts → створити акаунт без ролей → Keys → Add key → JSON.
3. GA4 → Admin → Property access management → додати email сервісного акаунта з роллю **Viewer**.
4. Вміст JSON-ключа — у секрет GitHub `GA4_SERVICE_ACCOUNT_JSON`.

**Варіант Б: Workload Identity Federation** (без ключа; потрібен, якщо в організації заборонено
створювати ключі, `iam.disableServiceAccountKeyCreation`). GitHub Actions отримує короткий OIDC-токен,
Google обмінює його на токен сервісного акаунта, і жоден секрет ніде не лежить. У `daily.yml` і
`weekly.yml` вже є крок `google-github-actions/auth`. Він вмикається, коли задані змінні репозиторію
`GCP_WIF_PROVIDER` і `GCP_SERVICE_ACCOUNT`. Налаштування (Cloud Shell, замініть `PROJECT_ID` і `OWNER/REPO`):

```bash
PROJECT_ID=my-project
REPO=OWNER/REPO
PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
gcloud services enable analyticsdata.googleapis.com iamcredentials.googleapis.com sts.googleapis.com --project=$PROJECT_ID
gcloud iam service-accounts create ga4-reader --project=$PROJECT_ID --display-name="Daily Pulse GA4 reader"
gcloud iam workload-identity-pools create github --project=$PROJECT_ID --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers create-oidc daily-pulse --project=$PROJECT_ID --location=global \
  --workload-identity-pool=github --display-name="Daily Pulse repo" \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository=='$REPO'"
gcloud iam service-accounts add-iam-policy-binding ga4-reader@$PROJECT_ID.iam.gserviceaccount.com --project=$PROJECT_ID \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"
echo "GCP_WIF_PROVIDER=projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/daily-pulse"
echo "GCP_SERVICE_ACCOUNT=ga4-reader@$PROJECT_ID.iam.gserviceaccount.com"
```

Далі:

1. GA4 → Admin → Property access management → додати `ga4-reader@PROJECT_ID.iam.gserviceaccount.com` з роллю **Viewer**.
2. GitHub → Settings → Secrets and variables → Actions → **Variables** → додати два значення, які
   вивела остання команда: `GCP_WIF_PROVIDER` і `GCP_SERVICE_ACCOUNT`. Це не секрети, тому змінні.
3. Actions → Daily Pulse — daily → Run workflow. У лозі кроку run має бути `[ga4] API ads: … рядків`.

`attribute-condition` пускає лише workflow з вашого репозиторію; форк чи інший репозиторій токен не
отримає. Якщо задані обидва варіанти, береться JSON-ключ.

Локально без ключа: `gcloud auth application-default login --scopes https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform`.

**GA4 як конектор claude.ai** (для хмарних сесій і щоденного cron): розгорнути `analytics-mcp` на
Cloud Run з Google OAuth і додати як custom connector — покроково в [docs/ga4-mcp-cloud-run.md](docs/ga4-mcp-cloud-run.md).

**Поки GA4 не підключений** — синтетичні дампи, щоб прогнати пайплайн (звіт отримує помітне попередження):
`python scripts/synthetic_ga4_dump.py --property <id> --since <дата> --until <дата> --meta-account act_<id>`
(`--scenario utm_break` — імітація зламу UTM в останні 2 дні).

**Локальний GA4 MCP**, якщо немає конектора claude.ai:

```bash
gcloud auth application-default login --scopes https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform --client-id-file=/шлях/до/client_secret.json
export GOOGLE_CLOUD_PROJECT=<id проєкту>   # потім `claude` у корені репозиторію → /mcp → analytics-mcp
```

**Альтернативи для Google Ads**: `google_source: mcp` (офіційний
[googleads/google-ads-mcp](https://github.com/googleads/google-ads-mcp), дамп `raw/google/<customer_id>.json`)
або `google_source: api` (REST v26, `GOOGLE_ADS_DEVELOPER_TOKEN`, `GOOGLE_ADS_CLIENT_ID`,
`GOOGLE_ADS_CLIENT_SECRET`, `GOOGLE_ADS_REFRESH_TOKEN`, опційно `GOOGLE_ADS_LOGIN_CUSTOMER_ID`).
Без даних інгест Google повертає порожньо з попередженням, а звіт будується лише по Meta.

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

## Дашборд

`python scripts/export_dashboard.py --config <конфіг> --date <дата> --out <тека> [--checks checks.json]` —
файли JSON (KPI, кампанії, флаги, канали WoW, pacing, інсайти, журнал запусків, стан підсистем) для
дашборда-артефакту claude.ai. Числа ті самі, що у звітах: рахує той самий пайплайн.

## Розклад (GitHub Actions)

`daily.yml` запускається о `0 6,7 * * *` UTC, `weekly.yml` — о `30 6,7 * * 1` UTC. Крок guard пропускає
той запуск, де за Києвом не 09:xx, тож час правильний і взимку, і влітку. Без секрету `CLIENTS_REAL_YAML`
workflow працює на синтетиці. Секрети: `ANTHROPIC_API_KEY`, `TG_BOT_TOKEN`, `TG_CHAT_*`, `SHEET_ID`,
`SHEETS_WEBHOOK_URL`, `META_ACCESS_TOKEN`, `GA4_SERVICE_ACCOUNT_JSON`, `GOOGLE_ADS_*`, `KEYCRM_API_KEY`, `CLIENTS_REAL_YAML`.
Змінні (не секрети) для GA4 без ключа: `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`. Звіти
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

## Демо (Loom)

Сценарій на 2 хвилини з таймінгами і текстом озвучки — [docs/demo-script.md](docs/demo-script.md).
Відео зібране на демо-клієнті, без реальних даних.

## Тести

```bash
python scripts/gen_synthetic.py   # детермінований (seed 7), CSV уже в репозиторії
python -m pytest -q
```
