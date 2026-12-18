# Payday — Telegram payment service backend

Backend foundation for a PayDay-style Telegram Mini App. The internal USDT balance is an accounting unit for service payments, not a self-custody wallet. This repository is a **development scaffold**, not production-ready financial software.

## Stack
- Python 3.12
- FastAPI + Pydantic Settings
- PostgreSQL + SQLAlchemy 2 async
- Alembic migrations
- Redis (reserved for queues/cache; no financial state is stored there)
- Docker Compose

## Included
- Telegram Web App `initData` signature verification (HMAC-SHA256, freshness check)
- Auth endpoint that creates/loads a user
- PostgreSQL models for users, ledger accounts, ledger transactions, ledger entries, idempotency records
- Double-entry ledger service with atomic transactions and balance checks
- Decimal-based provider fee gross-up quotes (round payable amount upward)
- Separate direct USDT top-up routes for xRocket Pay, Crypto Pay (CryptoBot), and LavePay; each provider uses its own invoice and webhook
- Signature verification for Crypto Pay, xRocket Pay and LavePay
- Deposit persistence model with immutable quote snapshot and actual settlement fields
- Health/readiness endpoints
- Initial migration and tests

## Important launch blockers
1. Obtain written LavePay approval for the exact custodial, end-user wallet model and intended geography.
2. Confirm the current API base URL, authentication scheme, request/response schemas, webhook signature format, supported networks/assets, limits, fees, and payout/QR permissions from the merchant's actual documentation/account.
3. Complete legal, AML/KYC, sanctions, privacy, and consumer-protection review for the jurisdictions served.
4. Have the ledger, key management, withdrawal controls, reconciliation, and infrastructure independently reviewed before real funds are accepted.

Do not put API secrets, bot tokens, or private keys in source control. Do not expose provider credentials to the Mini App.

## Run locally
```bash
cp .env.example .env
docker compose up --build
```
API: http://localhost:8000  
Swagger: http://localhost:8000/docs  
Health: http://localhost:8000/health  
Readiness: http://localhost:8000/ready

For local development only, configure `TELEGRAM_AUTH_DISABLED=true`. Never enable this in production.

## Database migrations
Inside the API container:
```bash
alembic upgrade head
```
The application does not auto-create production tables at startup.

## Telegram authentication
The Mini App sends the raw Telegram `initData` string to `POST /api/v1/auth/telegram`.
The backend verifies the signature using `TELEGRAM_BOT_TOKEN`, checks `auth_date`, then returns a short-lived development JWT.

The JWT implementation in this scaffold is intentionally minimal. Before production, add key rotation, refresh/revocation strategy, device/session controls, rate limits, and security review.

## Ledger rules
- Store USDT amounts as `NUMERIC`, never float.
- Ledger entries are append-only.
- A transaction must balance: total debits == total credits for the asset.
- User-visible available balance is derived from posted ledger entries, not a mutable balance field.
- External operations must reserve funds and use idempotency keys before provider calls.
- A timeout means "unknown", not "failed"; reconcile before retrying a payout.

## Deposits (xRocket, Crypto Pay, and LavePay)

The Mini App offers three independent top-up routes. The customer selects a provider, enters the amount to credit, and the backend grosses up the provider invoice using that provider's `PAYMENT_FEE_*` and `PAYMENT_FIXED_FEE_*` settings. All providers credit the same internal USDT available balance.

- `POST /api/v1/deposits/quote` — JSON `{ "receive_amount": "25.00", "provider": "xrocket|cryptopay|lavepay" }`; provider defaults to `lavepay` for backward compatibility.
- `POST /api/v1/deposits` — same JSON, Telegram JWT, and `Idempotency-Key` header (16–64 characters); creates a provider-specific invoice.
- `GET /api/v1/deposits` — latest top-ups for the authenticated user.
- `GET /api/v1/deposits/{deposit_id}` — owner-only status; polls the selected provider where supported.
- `POST /api/v1/webhooks/xrocket` — xRocket Pay signed invoice events.
- `POST /api/v1/webhooks/cryptopay` — Crypto Pay signed `invoice_paid` updates.
- `POST /api/v1/webhooks/lavepay` — LavePay signed invoice events.

Each provider has its own invoice, payment URL, credentials, fee settings, and webhook. All three use a stable `deposit:<uuid>` ledger reference, so repeated events or status polls cannot credit twice. A payment is credited only after the invoice ID, gross amount, USDT asset, and expected net amount match. Fee/net mismatches and late payments after a terminal state are held in `review`; balances are not silently adjusted. Provider-side refunds after credit are flagged for operator review rather than automatically debiting funds a customer may already have spent.

### Background deposit reconciliation worker

`docker compose up -d --build` now starts a separate `deposit-worker` service after the API is healthy. It checks pending/created invoices for LavePay, xRocket, and Crypto Pay, so a missed webhook does not leave a paid invoice pending indefinitely. Webhooks remain the primary path; the worker is a recovery path only.

The worker uses PostgreSQL row locks (`SKIP LOCKED`) so multiple worker replicas do not reconcile the same deposit concurrently. It never creates replacement invoices, never treats a timeout as a failed payment, and only credits after the same provider-specific amount/asset/invoice checks used by webhook settlement. Provider/API errors are retried with a configurable backoff. Deposits in `review`, `paid`, `expired`, or `failed` are deliberately excluded from automatic polling and require the existing manual review flow where applicable. Worker liveness and the last cycle outcome are persisted in `worker_heartbeats` (migration `0007_worker_monitoring`).

Settings: `DEPOSIT_RECONCILE_INTERVAL_SECONDS` (default 45), `DEPOSIT_RECONCILE_ERROR_BACKOFF_SECONDS` (default 120), and `DEPOSIT_RECONCILE_BATCH_SIZE` (default 100). Migration `0006_deposit_reconciliation` adds the per-deposit scheduling field.


Configure `XROCKET_API_TOKEN`, `XROCKET_WEBHOOK_SECRET`, and a public HTTPS `XROCKET_WEBHOOK_URL` such as `https://your-domain/api/v1/webhooks/xrocket`; the xRocket app must use the current Pay API. Configure `CRYPTOPAY_API_TOKEN` and register `https://your-domain/api/v1/webhooks/cryptopay` in CryptoBot's Crypto Pay app settings. LavePay continues to use `LAVEPAY_API_KEY`, `LAVEPAY_WEBHOOK_SECRET`, and its existing webhook. Set `PAYMENT_FEE_XROCKET`, `PAYMENT_FEE_CRYPTOPAY`, and `PAYMENT_FEE_LAVEPAY` to the actual merchant fee expectations. If the provider's actual net differs from the quote, the deposit goes to manual review.

The automated tests mock provider HTTP calls. They do not verify live merchant accounts, real webhook delivery, live provider settlement, or PostgreSQL production concurrency.


## PayDay-style service layer (development increment)

The product is a Telegram payment service, not a self-custody wallet. The internal
USDT ledger is only the accounting balance used to pay for services.

This increment adds:

- `GET /api/v1/services` — enabled service catalogue;
- `GET /api/v1/wallet/balance` — authenticated user's internal balance;
- `GET /api/v1/wallet/transactions` — ledger history;
- `POST /api/v1/payments/orders` — creates an idempotent service order and reserves the user's balance before submitting it to LavePay;
- `GET /api/v1/payments/orders` — user's order history.

A provider-confirmed success captures the actual LavePay debit and releases unused reserve. A provider-confirmed failure releases the reserve. Ambiguous network outcomes remain reserved for reconciliation.

Service catalogue rows are intentionally disabled by default. Populate
`payment_services` only after connecting and testing a supplier integration.

Run migrations with `alembic upgrade head` after configuring PostgreSQL. This
code has been syntax-compiled in the build environment; database integration tests
require PostgreSQL and `asyncpg` from `backend/requirements.txt`.

## LavePay fulfilment and internal balance reservation (v6 increment)

The product is a PayDay-style payment app. The user's USDT amount is an internal
accounting balance; there is no user-facing crypto withdrawal feature.

The LavePay fulfilment adapter supports the documented order APIs for:

- Steam top-ups (`provider_config.kind = "steam"`);
- Russian mobile top-ups (`provider_config.kind = "mobile"`);
- Telegram Stars / Premium (`provider_config.kind = "telegram"`, with
  `provider_config.telegram_service = "stars"` or `"premium"`).

`POST /api/v1/payments/orders` now requires `max_debit` (USDT), reserves that
amount from the user's available balance, and submits the provider order with the
same idempotency key. `GET /api/v1/payments/orders/{id}` polls LavePay if an order
is processing or in review. `POST /api/v1/webhooks/lavepay` validates the raw-body
HMAC signature and deduplicates event IDs. A confirmed completed order captures
the provider's actual `debit` and releases unused reserve; a confirmed failure
releases the full reserve. An ambiguous network result keeps funds reserved for
reconciliation rather than risking a second charge.

Configure `LAVEPAY_API_KEY` and `LAVEPAY_WEBHOOK_SECRET` only in the server `.env`.
In the LavePay merchant settings, enable API payouts and configure the webhook URL
as `https://YOUR_DOMAIN/api/v1/webhooks/lavepay`. The provider may reject requests
until the merchant is approved and API payouts are enabled. The enabled service
catalogue rows must be seeded by an administrator with the correct provider
configuration and limits; they remain disabled by default.

This is still an integration increment, not production approval. The merchant balance at LavePay is pooled backing for users' internal balances. A read-only reconciliation endpoint is included, but live reconciliation must be run and discrepancies explained before launch. PostgreSQL concurrency tests, webhook replay tests against a real merchant test setup, AML/KYC/legal approval, operational monitoring, and a full security review remain launch blockers. Never retry an ambiguous order with a new idempotency key.

## Сверка баланса LavePay (администратор)

Добавлен read-only endpoint `GET /api/v1/admin/reconciliation/lavepay`. Он запрашивает `GET /me` и `GET /history` у LavePay, считает локальные пользовательские обязательства по счетам `available` и `reserved` и возвращает предварительное сравнение. История поддерживает `history_limit` (1–200) и `history_before` (курсор `next_cursor`).

Защита: задайте длинный случайный `ADMIN_API_TOKEN` в серверном `.env` и передавайте его в заголовке `X-Admin-Token`. Не помещайте этот токен в Mini App или клиентский код. Endpoint ничего не списывает и не корректирует автоматически.

**Важно:** статус `balanced` означает только совпадение текущей суммы пользовательских обязательств с текущим балансом мерчанта и корректное количество депозитных проводок. Любые ручные движения, комиссии, возвраты и операции вне приложения могут создать расхождение. Endpoint ничего не исправляет автоматически; каждое расхождение нужно расследовать вручную.


## Mini App интерфейс (v9)

В `frontend/` добавлен адаптивный Telegram Mini App интерфейс: главная с балансом, экран пополнения с серверной котировкой, каталог услуг, форма заказа и история операций. Клиент получает Telegram `initData`, обменивает его на JWT через `/api/v1/auth/telegram` и обращается к API только через same-origin Nginx proxy; секреты провайдеров и админский токен в браузер не попадают.

- `POST /api/v1/deposits/quote` — авторизованная серверная котировка `{ "receive_amount": "25.00", "provider": "xrocket|cryptopay|lavepay" }`; возвращает `pay_amount`, `fee_amount` и `receive_amount`. Фронтенд не рассчитывает комиссию самостоятельно.
- Веб-клиент: `http://localhost:8080` после `docker compose up --build`.
- Nginx отдаёт SPA и проксирует `/api/` в FastAPI. Для Telegram настройте URL Mini App на публичный HTTPS адрес этого frontend.

Форма заказа передаёт верхний предел `max_debit` для резервирования суммы; пользователь должен сверить получателя, количество и лимит перед подтверждением. Доступность реальных услуг определяется включённым каталогом в БД. Отдельная административная страница `/admin.html` позволяет включать и настраивать каталог; серверная оценка цены поставщика до заказа пока не реализована — `max_debit` вводится пользователем как защитный предел.

Для локального просмотра вне Telegram потребуется отдельный dev-режим авторизации; он намеренно не реализован в клиенте. Не включайте `TELEGRAM_AUTH_DISABLED` в production.


## Административная панель (v10)

После сборки frontend доступна по адресу `https://YOUR_DOMAIN/admin.html`. Для входа задайте уникальный случайный `ADMIN_API_TOKEN` длиной не менее 32 символов в серверном `.env` (не используйте JWT secret или токен Telegram). Токен передаётся только в `X-Admin-Token`, хранится в `sessionStorage` текущей вкладки и не встраивается в Mini App. Nginx отдельно ограничивает частоту запросов к `/api/v1/admin/*`; страница помечена `noindex` и отдаётся без кеширования.

В панели доступны: сводные показатели; отдельная вкладка «Мониторинг» со статусом фонового обработчика, временем последнего heartbeat, статистикой пополнений по провайдерам, зависшими депозитами, операциями на ручной проверке и необработанными webhook-событиями (автообновление раз в 30 секунд); поиск пользователей и изменение их статуса (`active`, `restricted`, `closed`); просмотр депозитов и заказов; создание/редактирование услуг, лимитов и разрешённых параметров LavePay; read-only сверка LavePay; журнал административных изменений. Изменение статуса пользователя и каталога записывается в `admin_audit_logs` (миграция `0004_admin_control_plane`). Мониторинг доступен через read-only `GET /api/v1/admin/monitoring`; heartbeat фонового обработчика появляется после первого цикла worker.

`provider_config` ограничен несекретными ключами `kind`, `telegram_service`, `steam_currency`. API-ключи провайдера остаются только в серверном `.env`. Панель намеренно не предоставляет кнопку ручного зачисления/списания или принудительного завершения заказа: спорные депозиты и заказы нельзя закрывать произвольным изменением статуса без сверки с провайдером и двойной бухгалтерией.

Перед первым входом выполните `alembic upgrade head` (включая миграцию `0007_worker_monitoring`), задайте `ADMIN_API_TOKEN` и пересоберите frontend: `docker compose up --build -d`. Панель не заменяет VPN/IP allowlist, HTTPS, MFA, ротацию токенов и полноценный аудит доступа; для production ограничьте доступ к `/admin.html` на уровне reverse proxy или сетевого периметра.

## Оплата СБП QR с внутреннего баланса

Добавлен двухэтапный сценарий оплаты QR-кода магазина:

1. `POST /api/v1/payments/qr/quote` с `Idempotency-Key` и `qr` — LavePay проверяет QR и возвращает получателя, сумму RUB, точное списание USDT и срок действия котировки. На этом этапе средства пользователя не резервируются.
2. Mini App показывает получателя, сумму и списание; пользователь явно подтверждает оплату.
3. `POST /api/v1/payments/qr/{order_id}/confirm` резервирует точное значение `debit` из котировки и вызывает `POST /qr/payments` с тем же idempotency key.
4. При `completed` фактическое списание фиксируется в ledger; при `failed` резерв освобождается; при неоднозначном сетевом исходе резерв сохраняется до проверки статуса или вебхука.
5. `qr_payment.reversed` зачисляет пользователю только новую часть подтверждённого возврата `returned`; повторные события не создают повторное зачисление.

Для QR требуется включённый переключатель LavePay «Выплаты по API» и достаточный баланс мерчанта. QR-платёж необратим после исполнения, кроме отдельного возврата магазином; перед подтверждением обязательно показывайте пользователю получателя и сумму. Срок котировки короткий, поэтому проверку следует выполнять непосредственно перед подтверждением.

### Банковские карты и СБП — ограничения текущего LavePay API

В опубликованной документации LavePay на дату этой сборки hosted invoice поддерживает оплату через баланс Laveshka, перевод по сети, CryptoBot, xRocket и СБП для верифицированных мерчантов. Отдельного метода прямого приёма банковской карты в API/списке методов оплаты документация не описывает. `/card/payouts` — это обратное направление (продажа USDT с баланса мерчанта за рубли на карту), а не приём оплаты картой; оно намеренно не подключено как пополнение или оплата пользователя. Поэтому Mini App предлагает доступный hosted checkout и QR СБП, но не показывает фиктивную кнопку «Оплатить банковской картой».

Миграция `0005_sbp_qr_payments` добавляет quote id, срок котировки, сумму возврата и увеличивает поле QR до 2048 символов. Применяется обычным `alembic upgrade head` (в Docker Compose миграции запускаются при старте API).

## v12 reliability and operations

- Order settlement now refuses to capture funds after a terminal failure has already released the reserve. Conflicting provider terminal events are moved to `review` for manual reconciliation.
- Capture and release verify the reserved ledger balance before posting, preventing a negative reserved account if provider notifications arrive out of order or ledger state is inconsistent.
- `GET /api/v1/admin/operations/attention` provides a read-only queue of stale `submitting`/`processing`/`review` orders, unresolved deposits, and unprocessed provider webhooks. It requires `X-Admin-Token`; defaults to operations older than five minutes and supports `older_than_minutes` and `limit`.
- The operations endpoint does not replay webhooks or move money automatically. An operator must reconcile provider state before any manual correction.

## Telegram-уведомления об операционных проблемах (v16)

Добавлен отдельный `ops-monitor` watchdog, который работает независимо от API и `deposit-worker`. Он проверяет heartbeat обработчика и состояние платёжных очередей, отправляя сообщения администратору через Telegram Bot API. Поддерживаются несколько Telegram chat ID через список, разделённый запятыми.

Уведомления отправляются при следующих ситуациях:

- `deposit-worker` не присылает heartbeat или перешёл в degraded;
- появились пополнения со статусом `review`;
- пополнения `created/pending` не обновлялись более 10 минут;
- webhook-события остаются необработанными более 5 минут;
- заказы в `submitting/processing/review` не обновлялись более 10 минут.

При устранении проблемы отправляется сообщение о восстановлении. Повторные сообщения ограничены cooldown, чтобы не спамить: по умолчанию раз в 30 минут на каждый тип проблемы. Состояние дедупликации хранится в PostgreSQL (`ops_alert_states`, миграция `0008_ops_alerts`). Watchdog не изменяет статусы платежей, балансы или заказы.

Для включения добавьте в серверный `.env`:

```env
TELEGRAM_BOT_TOKEN=токен_вашего_бота
ADMIN_TELEGRAM_CHAT_IDS=123456789
OPS_MONITOR_INTERVAL_SECONDS=60
OPS_ALERT_REPEAT_SECONDS=1800
```

Чтобы получить chat ID, напишите вашему боту `/start`, затем получите `chat.id` из обновлений бота через Telegram Bot API `getUpdates`. Для группы добавьте бота в группу и используйте отрицательный chat ID. Не публикуйте токен бота. Можно указать несколько получателей: `ADMIN_TELEGRAM_CHAT_IDS=123456789,-1001234567890`.

После настройки выполните `docker compose up -d --build`. API применит миграцию `0008_ops_alerts`; Compose запустит отдельный контейнер `ops-monitor`. Вкладка «Мониторинг» покажет, настроены ли Telegram-уведомления и сколько чатов получают сообщения. Для фактической доставки нужен доступ контейнера к `api.telegram.org` и корректный `TELEGRAM_BOT_TOKEN`.


## Telegram bot process (long polling)

The FastAPI service does not itself consume Telegram updates. Run the bot as a
separate process using `python -m app.telegram_bot` (the `telegram-bot` service
is included in Docker Compose). It handles `/start` and `/help` and displays a
Mini App button when `TELEGRAM_WEBAPP_URL` is configured.

For Railway, create a second service from the same repository and branch:
- Root Directory: `/backend`
- Start Command: `python -m app.telegram_bot`
- Variables: add `TELEGRAM_BOT_TOKEN` with the same bot token used by the API,
  `TELEGRAM_WEBAPP_URL` with the public HTTPS URL of the deployed frontend,
  `DATABASE_URL` and `JWT_SECRET` (the shared settings module requires these
  values at startup; use Railway Reference Variables for the existing database
  and the same JWT secret as the API). The bot process itself does not connect
  to PostgreSQL or Redis.

Run exactly one polling instance for this bot token. If Telegram reports HTTP
409, another polling instance or an existing webhook is competing for updates.
This bot uses long polling; it does not automatically delete an existing webhook.


## Railway: один сервис `axepay`

Для деплоя backend установите Root Directory = `/backend` и Start Command:

```bash
python -m app.run_all
```

`app.run_all` запускает в одном Railway-сервисе API (на порту Railway `PORT`),
Telegram long polling, сверку пополнений и ops-monitor. Если один из процессов
завершается, supervisor останавливает остальные, чтобы Railway перезапустил
всю службу. Отдельные Railway-сервисы для этих процессов не нужны.

В Variables сервиса должны быть настроены как минимум `DATABASE_URL`,
`REDIS_URL` (если используется), `JWT_SECRET` и `TELEGRAM_BOT_TOKEN`.
Для кнопки Mini App дополнительно задайте `TELEGRAM_WEBAPP_URL`.


### Railway: Telegram Mini App in the same `axepay` service

The frontend is copied into `backend/app/static`, so the Railway service with Root Directory `/backend` serves it from the same HTTPS domain as the API. Set `TELEGRAM_WEBAPP_URL` to the public Railway domain of `axepay` (for example, `https://YOUR-AXEPAY-DOMAIN.up.railway.app`, without a trailing slash). The Mini App is served at `/`; API routes remain under `/api/v1`.


### Railway: устойчивый запуск в одном сервисе AXEPAY

В сервисе `axepay` оставьте Root Directory `/backend` и Start Command `python -m app.run_all`. Супервизор перезапускает упавший API, Telegram-бот или фоновый процесс отдельно, с увеличивающейся паузой; падение одного процесса больше не должно автоматически выключать остальные. Причину повторных падений всё равно нужно смотреть по строкам `Process ... exited` и traceback конкретного процесса.


## Railway migrations (single AXEPAY service)

Keep the service Root Directory set to `/backend`. Set Railway **Pre-deploy Command** to:

```bash
alembic upgrade head
```

The migration environment normalizes Railway PostgreSQL URLs to `postgresql+asyncpg://`, matching the application's async database driver. Keep the Start Command as `python -m app.run_all`.
