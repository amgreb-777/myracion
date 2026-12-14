# GA4 MCP на Cloud Run → custom connector у claude.ai

Мета: щоб хмарні сесії Claude Code (і щоденний scheduled task) бачили GA4.
Для цього офіційний сервер [`googleanalytics/google-analytics-mcp`](https://github.com/googleanalytics/google-analytics-mcp)
розгортається як HTTP MCP з вбудованим Google OAuth, а його URL додається в claude.ai як
custom connector.

```
claude.ai / Claude Code (cloud)
        │  MCP over HTTPS  (Bearer-токен, виданий нашим сервером)
        ▼
Cloud Run: analytics-mcp  ──►  Google OAuth (вхід під вашим Google-акаунтом)
        │                      scope: analytics.readonly
        ▼
GA4 Admin API + GA4 Data API (дані бачить лише той, хто залогінився)
```

Що варто знати наперед (перевірено в коді сервера):

| Факт | Наслідок |
|---|---|
| MCP-ендпоінт — `/mcp` | В claude.ai вставляємо `https://<service-url>/mcp` |
| Google redirect — `{ANALYTICS_MCP_ISSUER_URL}/oauth/callback` | Саме цей URI додаємо в OAuth-клієнт Google |
| Redirect claude.ai має бути в allowlist (`ANALYTICS_MCP_ALLOWED_REDIRECT_URIS`) | Інакше claude.ai отримає `invalid_redirect_uri` |
| Реєстрації клієнтів і токени тримаються **в пам'яті процесу** | Рівно **1 інстанс** (`--max-instances 1`); після рестарту — Reconnect у claude.ai |
| Scope лише `analytics.readonly` (поки `ANALYTICS_MCP_ALLOW_WRITE` не ввімкнено) | Сервер нічого не може змінити в GA4 |
| Google запитується з `access_type=offline` + `prompt=consent` | Refresh-токен є, доступ оновлюється сам (поки інстанс живий) |

---

## 0. Що потрібно

- Google-акаунт, який має **щонайменше Viewer** на потрібному GA4 property
  (GA4 → Admin → Property access management).
- Billing account у Google Cloud (Cloud Run платний, але для одного користувача — копійки, див. §10).
- Браузер. Усі команди виконуються в **Google Cloud Shell**
  (https://shell.cloud.google.com — там уже є `gcloud`, `git`, `curl`), нічого ставити на Windows не треба.

---

## 1. Проєкт і змінні

У Cloud Shell:

```bash
# Унікальний ID проєкту (6–30 символів, малі літери/цифри/дефіс)
export PROJECT_ID=ga4-mcp-$RANDOM
export REGION=europe-west1          # або europe-central2 (Варшава)
export SERVICE=analytics-mcp
export RUNTIME_SA=ga4-mcp-runner

gcloud projects create "$PROJECT_ID" --name="GA4 MCP"
gcloud config set project "$PROJECT_ID"
```

> Якщо хочете використати вже наявний проєкт — пропустіть `projects create` і
> задайте `PROJECT_ID` його ID.

Прив'язати billing:

```bash
gcloud billing accounts list                      # скопіюйте ACCOUNT_ID (XXXXXX-XXXXXX-XXXXXX)
gcloud billing projects link "$PROJECT_ID" --billing-account=XXXXXX-XXXXXX-XXXXXX
```

Увімкнути API:

```bash
gcloud services enable \
  run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com iam.googleapis.com \
  analyticsadmin.googleapis.com analyticsdata.googleapis.com
```

URL сервісу Cloud Run детермінований (`https://SERVICE-PROJECT_NUMBER.REGION.run.app`),
тому обчислюємо його **до** деплою — це дозволяє налаштувати OAuth за один прохід:

```bash
export PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
export SERVICE_URL="https://${SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app"
echo "Service URL:   $SERVICE_URL"
echo "Redirect URI:  $SERVICE_URL/oauth/callback"
echo "MCP URL:       $SERVICE_URL/mcp"
```

Збережіть ці три рядки — вони знадобляться далі.

> Cloud Shell може «заснути» і забути змінні. Якщо так сталося — повторіть `export`-и з цього розділу
> (з тим самим `PROJECT_ID`, а не `$RANDOM`).

---

## 2. OAuth consent screen (Google Auth Platform)

Console → **Google Auth Platform** (раніше «APIs & Services → OAuth consent screen»):
https://console.cloud.google.com/auth/overview — переконайтеся, що зверху вибрано ваш проєкт.

1. **Get started / Branding**
   - App name: `GA4 MCP` (будь-що)
   - User support email: ваш email
   - Developer contact email: ваш email
2. **Audience** → User type: **External** (для звичайного @gmail.com інших варіантів немає;
   **Internal** — лише якщо це Google Workspace і всі користувачі з вашого домену).
3. **Data access** → *Add or remove scopes* → вставте вручну
   `https://www.googleapis.com/auth/analytics.readonly` → *Update* → *Save*.
4. **Audience → Test users** → *Add users* → ваш Google-акаунт (той, що має доступ до GA4).

### Testing чи Production — важливо

- У статусі **Testing** refresh-токени Google живуть **7 днів** → раз на тиждень доведеться
  робити Reconnect у claude.ai.
- Щоб цього уникнути: **Audience → Publish app → In production**. Верифікацію Google проходити
  **не обов'язково**: `analytics.readonly` — sensitive scope, тому неверифікований застосунок
  просто покаже попередження «Google hasn't verified this app» (тиснете *Advanced →
  Go to GA4 MCP (unsafe)*) і матиме ліміт 100 користувачів — для нас це ок.

Рекомендація: спершу все налагодити в Testing, потім перевести в Production.

---

## 3. OAuth client (Web application)

**Google Auth Platform → Clients → Create client**:

- Application type: **Web application**
- Name: `analytics-mcp cloud run`
- **Authorized redirect URIs** → *Add URI* → `https://analytics-mcp-<PROJECT_NUMBER>.<REGION>.run.app/oauth/callback`
  (рядок «Redirect URI» з кроку 1; без слеша в кінці, `https`, точний збіг)
- Authorized JavaScript origins — не потрібні.
- *Create*.

Скопіюйте **Client ID** і **Client secret** (у новому інтерфейсі секрет показується один раз —
натисніть *Download JSON* про запас і зберігайте файл у надійному місці, не в репозиторії).

Client ID — не секрет, його можна тримати в змінній:

```bash
export OAUTH_CLIENT_ID="xxxxxxxxxxxx-xxxxxxxxxxxxxxxxxxxxxxxx.apps.googleusercontent.com"
```

---

## 4. Секрет у Secret Manager + сервісний акаунт

Client secret кладемо в Secret Manager так, щоб він не потрапив в історію shell:

```bash
read -rs OAUTH_SECRET        # вставте секрет і натисніть Enter (на екрані нічого не з'явиться)
printf '%s' "$OAUTH_SECRET" | gcloud secrets create ga4-mcp-oauth-client-secret \
  --replication-policy=automatic --data-file=-
unset OAUTH_SECRET
```

Окремий runtime-акаунт для сервісу (без жодних ролей на GA4 — дані він бере токеном
залогіненого користувача; йому потрібен лише доступ до секрету):

```bash
gcloud iam service-accounts create "$RUNTIME_SA" --display-name="analytics-mcp runtime"

gcloud secrets add-iam-policy-binding ga4-mcp-oauth-client-secret \
  --member="serviceAccount:${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role=roles/secretmanager.secretAccessor
```

Деплой із сорсів збирає образ через Cloud Build від імені default compute SA. У нових
проєктах йому часто бракує прав — даємо одразу (інакше буде помилка `storage.objects.get` /
`PERMISSION_DENIED` під час білду):

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role=roles/run.builder
```

---

## 5. Код сервера

```bash
cd ~
git clone https://github.com/googleanalytics/google-analytics-mcp.git
cd google-analytics-mcp
git log -1 --oneline      # запам'ятайте коміт, який деплоїте
```

У репозиторії вже є `Dockerfile` (python:3.12-slim, non-root користувач, `PORT=8080`,
`ANALYTICS_MCP_STATELESS_HTTP=true`, запуск `analytics-mcp --transport http --host 0.0.0.0`) —
нічого міняти не треба.

---

## 6. Деплой

Змінні оточення задаємо файлом — так не треба екранувати коми в списку redirect URI:

```bash
cat > ~/ga4-mcp-env.yaml <<EOF
ANALYTICS_MCP_OAUTH: "true"
ANALYTICS_MCP_ISSUER_URL: "${SERVICE_URL}"
ANALYTICS_MCP_ALLOWED_REDIRECT_URIS: "https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback"
GOOGLE_OAUTH_CLIENT_ID: "${OAUTH_CLIENT_ID}"
EOF
cat ~/ga4-mcp-env.yaml     # перевірте, що URL і Client ID підставились
```

```bash
gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --service-account "${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --allow-unauthenticated \
  --min-instances 1 \
  --max-instances 1 \
  --cpu 1 --memory 512Mi \
  --env-vars-file ~/ga4-mcp-env.yaml \
  --set-secrets "GOOGLE_OAUTH_CLIENT_SECRET=ga4-mcp-oauth-client-secret:latest"
```

- На питання про створення Artifact Registry репозиторію `cloud-run-source-deploy` — `Y`.
- Білд триває 2–4 хв. У кінці буде `Service URL: https://...run.app`.

Пояснення прапорців:

| Прапорець | Навіщо |
|---|---|
| `--allow-unauthenticated` | claude.ai має достукатися до сервісу без Google IAM. Захист — OAuth самого MCP: без токена `/mcp` відповідає 401 |
| `--max-instances 1` | OAuth-стан у пам'яті: другий інстанс не знав би про токени першого → випадкові 401 |
| `--min-instances 1` | Без цього Cloud Run гасить інстанс після простою, пам'ять губиться → щоразу Reconnect. Для щоденного cron — практично обов'язково |
| `--env-vars-file` | Вмикає OAuth, задає публічний URL (issuer) і дозволені redirect claude.ai |
| `--set-secrets` | Client secret монтується в env з Secret Manager, не світиться в конфігу |

`ANALYTICS_MCP_ALLOW_WRITE` **не** задаємо — сервер лишається read-only.
`ANALYTICS_MCP_DCR_TOKEN` **не** задаємо — claude.ai реєструється через відкритий
Dynamic Client Registration і не вміє передавати initial access token.

Перевірте, що фактичний URL збігається з обчисленим:

```bash
gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)'
echo "$SERVICE_URL"
```

Cloud Run може показати URL іншого вигляду (`https://analytics-mcp-xxxxxxxx-ew.a.run.app`) — це нормально,
обидва ведуть на той самий сервіс. Головне — щоб `ANALYTICS_MCP_ISSUER_URL`, redirect URI
в OAuth-клієнті та URL у claude.ai використовували **один і той самий** варіант (`$SERVICE_URL`).

---

## 7. Перевірка сервера

```bash
# 1) OAuth-метадані — має бути JSON з issuer = $SERVICE_URL
curl -s "$SERVICE_URL/.well-known/oauth-authorization-server" | python3 -m json.tool

# 2) MCP без токена — очікуємо HTTP 401 і заголовок WWW-Authenticate
curl -si -X POST "$SERVICE_URL/mcp" -H 'content-type: application/json' -d '{}' | head -5

# 3) Логи старту
gcloud run services logs read "$SERVICE" --region "$REGION" --limit 50
```

У логах має бути рядок на кшталт:
`MCP OAuth enabled: loopback redirect URIs allowed; additional allowed redirect URIs: https://claude.ai/api/mcp/auth_callback, https://claude.com/api/mcp/auth_callback; DCR initial access token: disabled.`

Якщо замість цього `ValueError: --oauth requires GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET` —
не підтягнувся секрет або Client ID (див. §11).

---

## 8. Доступ до GA4

- Акаунт, під яким логінитесь, має бути у **Property access management** з роллю
  **Viewer** (або вище) на потрібному property.
- Для метрик витрат Google Ads (`advertiserAdCost`, `advertiserAdClicks`, `advertiserAdImpressions`)
  у GA4 має бути **Admin → Product links → Google Ads links** на потрібний Ads-акаунт.
  Без лінку ці метрики будуть нулями/порожні, UTM-конверсії все одно працюватимуть.

---

## 9. Підключення в claude.ai

1. https://claude.ai/customize/connectors (Settings → Connectors) → **Add custom connector**.
   - Name: `GA4`
   - Remote MCP server URL: `https://analytics-mcp-<PROJECT_NUMBER>.<REGION>.run.app/mcp`
     (рядок «MCP URL» з кроку 1 — **з `/mcp` у кінці**)
   - *Advanced settings* → OAuth Client ID / Secret — **лишити порожніми**
     (claude.ai зареєструється сам через DCR; це **не** Google Client ID).
   - *Add*.
   > Якщо кнопки *Add custom connector* немає (Team/Enterprise організація) — custom connector
   > додає власник організації: Admin settings → Connectors → Add custom connector, тим самим URL.
2. Біля конектора **Connect** → відкриється Google → виберіть акаунт з доступом до GA4 →
   (якщо застосунок у Production без верифікації: *Advanced → Go to GA4 MCP (unsafe)*) →
   дозвольте «See and download your Google Analytics data» → повернення в claude.ai, статус *Connected*.
3. Перевірка у звичайному чаті claude.ai (з увімкненим конектором GA4):
   «Виклич get_account_summaries» — має показати ваші акаунти й properties.
4. **Почніть нову сесію Claude Code** (конектори підвантажуються лише на старті сесії).
   Там будуть доступні `run_report`, `get_account_summaries`, `get_property_details`,
   `run_realtime_report`, `get_custom_dimensions_and_metrics` тощо.
5. Для щоденного звіту за розкладом: при створенні scheduled task додайте йому конектори
   `GA4` і `Meta ADS` — інакше нові сесії, які він запускає, їх не матимуть.

---

## 10. Вартість (орієнтовно)

- `--min-instances 1`, 1 vCPU / 512 MiB, білінг «CPU only during requests»: простій
  інстансу тарифікується за idle-ставкою — порядку **~$10/міс** (частину покриває free tier
  Cloud Run). Точно — в https://cloud.google.com/products/calculator.
- Варіант без витрат на простій: `--min-instances 0`. Тоді після ~15 хв без запитів інстанс
  гасне, і **кожен запуск звіту вимагатиме Reconnect** у claude.ai — для автоматичного cron не підходить.
- Cloud Build, Artifact Registry, Secret Manager — копійки або в межах free tier.
- Бюджет-алерт: Billing → Budgets & alerts → Create budget (наприклад, $15).

---

## 11. Типові проблеми

| Симптом | Причина | Що робити |
|---|---|---|
| Google: `Error 400: redirect_uri_mismatch` | Redirect URI в OAuth-клієнті ≠ `{ISSUER_URL}/oauth/callback` | Порівняйте посимвольно: `https`, домен, без слеша в кінці. Зміни в Google застосовуються за кілька хвилин |
| claude.ai: `invalid_redirect_uri` / помилка при реєстрації | Redirect claude.ai не в `ANALYTICS_MCP_ALLOWED_REDIRECT_URIS` | Перевірте `~/ga4-mcp-env.yaml`, передеплойте (§12) |
| Google: `access_denied` / «app is being tested» | Застосунок у Testing, а акаунт не в Test users | Додайте акаунт у Test users або опублікуйте (§2) |
| Конектор був Connected, а тепер 401 / «Unauthorized» | Інстанс перезапустився (новий деплой, обслуговування) або минув 7-денний строк у Testing | claude.ai → Connectors → GA4 → Disconnect → Connect |
| `run_report` → 403 `PERMISSION_DENIED` | Акаунт не має доступу до property, або API не увімкнені | Viewer на property (§8); `gcloud services list --enabled \| grep analytics` |
| `run_report` → помилка про несумісні dimensions/metrics | GA4 не дозволяє цю комбінацію в одному звіті | Розбити на два звіти (так і робить `/daily-report`) |
| Білд падає з `PERMISSION_DENIED` / `storage.objects.get` | У compute SA немає прав на Cloud Build | Роль `roles/run.builder` (§4) |
| Контейнер не стартує, `ValueError: --oauth requires ...` | Немає Client ID або секрету | `gcloud run services describe $SERVICE --region $REGION` → перевірити env і secret; доступ SA до секрету (§4) |
| `429 Too Many Requests` на `/register` | Вбудований rate-limit (20 реєстрацій/хв з одного IP) | Зачекати хвилину; не тиснути Connect багато разів поспіль |
| Конектор не видно в сесії Claude Code | Сесія стартувала до підключення | Нова сесія |

---

## 12. Оновлення, ротація, видалення

Оновити сервер до свіжої версії (змінні оточення і секрет зберігаються між деплоями):

```bash
cd ~/google-analytics-mcp && git pull
gcloud run deploy "$SERVICE" --source . --region "$REGION"
```

Після кожного деплою — Reconnect у claude.ai (стан у пам'яті скидається).

Змінити змінні оточення без перезбирання:

```bash
gcloud run services update "$SERVICE" --region "$REGION" --env-vars-file ~/ga4-mcp-env.yaml
```

Ротація client secret: Google Auth Platform → Clients → ваш клієнт → *Add secret*, потім

```bash
read -rs OAUTH_SECRET
printf '%s' "$OAUTH_SECRET" | gcloud secrets versions add ga4-mcp-oauth-client-secret --data-file=-
unset OAUTH_SECRET
gcloud run services update "$SERVICE" --region "$REGION" \
  --set-secrets "GOOGLE_OAUTH_CLIENT_SECRET=ga4-mcp-oauth-client-secret:latest"
```

і видаліть старий secret у консолі Google.

Відкликати доступ: https://myaccount.google.com/permissions → GA4 MCP → Remove access.

Видалити все:

```bash
gcloud run services delete "$SERVICE" --region "$REGION"
gcloud projects delete "$PROJECT_ID"      # якщо проєкт створювався лише під це
```

---

## 13. Безпека — коротко

- URL публічний, але `/mcp` без Bearer-токена повертає 401. Токен видається лише після входу
  через Google, і кожен бачить **тільки ті GA4 properties, до яких має доступ його власний акаунт**.
- Сторонній користувач теоретично може пройти OAuth своїм акаунтом (бо DCR відкритий) — він
  отримає лише свої дані, але споживатиме ресурси вашого Cloud Run. `--max-instances 1`
  обмежує витрати; при потребі — Cloud Armor перед сервісом (рекомендація з README сервера).
- Client secret — тільки в Secret Manager. Не комітьте його, `ga4-mcp-env.yaml`
  чи завантажений JSON у цей (публічний) репозиторій.
- Write-інструменти вимкнені; scope лише `analytics.readonly`.
