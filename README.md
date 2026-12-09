# HSE News Collector

## Linux-развёртывание

Актуальные команды, TLS, миграции, обновление, backup и restore описаны в
[DEPLOYMENT.md](DEPLOYMENT.md). Production Compose содержит postgres, admin, bot,
worker, nginx и одноразовый migrate. Начните с заполнения .env.example и действующего
TLS-сертификата. Обновление выполняется через `sh ops/deploy.sh`.

## Административная панель

В меню доступны ИИ API, версии промптов, планировщик, публикации, пользователи,
системные параметры и журналы. Для сохранения API-ключей задайте `AI_MASTER_KEY`
в окружении процесса. Ключ Fernet можно создать через
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
Сохраните мастер-ключ отдельно от БД и передайте одинаковое значение веб-приложению
и worker. Пустое поле API-ключа сохраняет прежний ключ.

Проверка модели требует явного подтверждения возможной тарификации. Введённый Base URL
должен вести на публичный HTTPS-адрес. Клиент проверяет DNS, закрепляет проверенный IP
и отклоняет перенаправления. Промпты сохраняются новыми версиями.

Настройки worker перечитываются при синхронизации, обычно в течение 30 секунд.
Ручные запуски выполняются через очередь TaskLog в отдельном worker. Отключение
периодической задачи сохраняет возможность её явного ручного запуска. Действующие
запросы завершаются со своими параметрами, новые операции читают обновлённые настройки.
Для полного набора функций примените миграции до `0010`.

Примените `python -m alembic upgrade head`, затем выполните
`python -m app.admin.initialize`. Команда запросит логин и пароль от 12 символов,
скрывая ввод пароля. Она создаёт первого администратора в общей базе проекта.
Панель доступна по адресу `/admin/` существующего FastAPI-приложения.
Для локального запуска используйте `uvicorn app.main:app`.

Cookie по умолчанию требуют HTTPS. Для разработки на localhost через HTTP задайте
`ADMIN_COOKIE_SECURE=false`. В production требуется HTTPS и защищённая cookie.
Сессия действует восемь часов, выход отзывает её в PostgreSQL. После пяти попыток
входа с одного IP действует ограничение на 15 минут. Формы защищены CSRF-токенами.

Доступны обзор системы, RSS-источники и категории. Архивирование выключает источник
с сохранением новостей и журнала. Проверка доступности учитывает SSRF-защиту и robots.txt,
а ручной сбор помещается в очередь worker. Порядок категорий применяется в боте.
Bootstrap хранится локально, поэтому панель не зависит от доступности CDN.

## Автоматические рассылки

Примените миграции и запустите `python -m app.scheduler.worker` или сервис `worker` в Docker Compose. Для автоматической доставки worker использует `TELEGRAM_BOT_TOKEN`. Пользователь выбирает категории, часовой пояс, дни и время через бота.

Интервалы в `system_settings` задаются в минутах. `processing_interval_minutes` по умолчанию равен 2, `delivery_interval_minutes` и `delivery_poll_minutes` равны 1, `cleanup_interval_minutes` равен 60. Для очереди ручного сбора `manual_collection_poll_seconds` задаётся в секундах. Индивидуальный интервал источника задаётся в `news_sources.check_interval_minutes`. Срок хранения задаёт `retention_days`.

После простоя worker восстанавливает отправки за последние 24 часа. Подтверждённые сообщения пропускаются при повторе. Если Telegram принял сообщение, а worker потерял ответ или завершился до сохранения квитанции, сообщение может прийти повторно.

## Новости по запросу

Команда `/news` и кнопка «Получить новости» формируют подборку по сохранённым категориям.
«Новости по категориям» позволяет выбрать одну из них, не меняя подписку.
Одна страница показывает одно событие, ссылки на оригиналы и кнопки перелистывания.
Перед повторным показом проверяются актуальность, категории и активность источников.
Повторный ручной запрос может показать уже просмотренные публикации.

По умолчанию используется хронологическая сортировка без ИИ. Для дополнительного
ранжирования настройте AI-профиль relevance и `system_settings.personalization.ai_enabled=true`.
Параметры `digest_limit` (10) и `freshness_hours` (24) задаются отдельными системными ключами.
В объекте `personalization` доступны candidate_limit (20), ai_timeout_seconds (5),
cooldown_seconds (10). При отказе ИИ сохраняется хронологический порядок.
Миграция 0007 добавляет PostgreSQL-координацию ограничения частоты ручных запросов.

## Telegram: регистрация и настройки

Задайте `TELEGRAM_BOT_TOKEN` в `.env`, примените миграции и инициализацию:
`python -m alembic upgrade head`, `python -m app.database.initialize`.
Запуск бота: `python -m app.bot` или `docker compose build admin`, затем
`docker compose up -d --no-build bot`. Контейнеры admin, bot, worker и migrate
используют один образ.
Бот использует long polling, работает в личных чатах и требует единственного процесса
на токен. Настроенный ранее webhook необходимо отключить перед переходом на polling.

Команды: /start, /categories, /schedule, /settings, /help; /cancel отменяет текущий диалог.
Первичная настройка включает несколько категорий, часовой пояс IANA, дни недели и до
восьми времён в формате ЧЧ:ММ. Флаг авторассылки применяется worker перед отправкой.
Повторный /start сохраняет параметры профиля.
FSM-черновик хранится в памяти и сбрасывается при перезапуске; сохранённые настройки
находятся в PostgreSQL. Категории и расписание можно открыть заново из меню.

## Централизованная обработка новостей

Примените `python -m alembic upgrade head` и `python -m app.database.initialize`.
Настройте AI-профили classification, summary и duplicates; worker выполняет NewsProcessor
каждые 2 минуты по умолчанию. Управление выполняется через сервис
`NewsProcessor(SessionFactory, AIClient(AIStore(SessionFactory)))`:
`await processor.run_batch()`, `await processor.process(article_id)` и
`await processor.retry(article_id)` для неуспешной обработки.

Параметры находятся в JSONB-значении system_settings с ключом `news_processor`.
Готовый результат имеет статус `processed`, summary, группу события и связи категорий.
Ошибки остаются в article_processing с кодом и временем следующего повтора.
Краткое содержание в текущей версии выбирается из исходных предложений: 2–4 предложения
на русском, максимум 600 символов по умолчанию. Это позволяет отклонять добавленные факты.
Очень короткий исходный текст не дополняется выдуманным содержимым и остаётся с ошибкой.
Существующие промпты автоматически не перезаписываются: стандартные версии можно
восстановить через `restore_prompts(session, restore=True)` с фиксацией транзакции.

## News Collector: этап RSS/Atom

После `python -m alembic upgrade head` задайте адреса источников в БД через существующий
API управления источниками. Реальные RSS-адреса СМИ не включены и не проверялись.
Новые источники имеют интервал 10 минут; `check_interval_minutes` задаёт индивидуальный
интервал, `settings.request_delay_seconds` — минимальную задержку для origin.
Запуск автономного процесса: `python -m app.scheduler.worker`.

Сервисный вызов из асинхронного приложения:

```python
from app.database.session import SessionFactory
from app.services.collector_service import CollectorService

service = CollectorService(SessionFactory)
# await service.collect_source(source_id)  # UUID активного источника
results = await service.collect_all()
```

Сбор соблюдает robots.txt, не скачивает страницы статей и не вызывает ИИ.
Если robots недоступен или запрещает URL, источник получает ошибку в collection_logs;
остальные источники продолжают работу. Для интеграционных тестов используйте только
изолированную БД через TEST_DATABASE_URL: тесты пересоздают её таблицы.

Production-oriented asynchronous service for collecting, normalizing and storing news for a
personal Telegram news aggregator. The repository includes collection, processing, personalization
and scheduled delivery.

## Architecture

The FastAPI process owns the admin interface and REST API. A separate `worker` restores and reconciles
per-source schedules from PostgreSQL, claims durable manual jobs, and runs adapters. All collectors
implement `fetch()`, `parse()` and `collect()`; the collector registry is the extension point for a
new source type.

Collection pipeline:

1. Acquire a PostgreSQL advisory lock derived from the source UUID.
2. Fetch with timeouts, retries, a response-size limit, checked redirects and conditional headers.
3. Parse RSS/Atom, mapped JSON API, or selector-driven HTML.
4. Normalize, classify, and calculate a SHA-256 content hash.
5. Insert with PostgreSQL `ON CONFLICT DO NOTHING`; database constraints keep repeats idempotent.
6. Persist counters and sanitized failure information in `collection_logs`.

HTML collection checks `robots.txt`, honors its crawl delay and supports a per-source delay. SSRF
defenses reject URL credentials and all private, loopback, link-local, multicast, reserved or
unspecified DNS results. Every redirect target is validated again.

## Requirements

- Docker Engine with Docker Compose v2 (recommended), or Python 3.12+ and PostgreSQL 14+
- PostgreSQL is mandatory for integration tests and runtime; SQLite is not supported

## Installation and configuration

```bash
cp .env.example .env
```

Change `POSTGRES_PASSWORD` and `API_KEY`. In production set `ENVIRONMENT=production`; startup then
rejects an absent API key. Adapter secrets are never placed directly into source JSON. Use an
environment reference such as `"value": "env:NEWS_SECRET_PROVIDER_KEY"` and provide the variable
to both application containers.

Common source settings:

- API: `params`, `headers`, `auth`, `items_path`, `field_mapping`. Auth supports bearer and API-key
  modes; secret values use `env:VARIABLE` references.
- HTML: `item_selector`, `link_selector`, `title_selector`, `description_selector`,
  `author_selector`, `date_selector`, `image_selector`, `extract_full_text`, and
  `request_delay_seconds`.
- RSS/Atom needs no adapter settings.

## Run

Build images, then run the migration once as a distinct deployment step. The API and worker do not
migrate automatically, preventing several replicas from racing migrations.

```bash
sh ops/deploy.sh
docker compose run --rm --no-deps admin python -m app.admin.initialize
sh ops/status.sh https://news.example.com
```

After the initial migration, the requested command is sufficient:

```bash
sh ops/deploy.sh
```

OpenAPI is at `http://localhost:8000/docs`. Mutating source endpoints and manual collection require
`X-API-Key`; read endpoints are available to internal consumers. Manual collection returns HTTP 202
and an operation UUID immediately. Poll `/api/v1/collection-logs` for the outcome.

```bash
curl -X POST http://localhost:8000/api/v1/sources \
  -H 'Content-Type: application/json' -H "X-API-Key: $API_KEY" \
  -d '{"name":"Example feed","url":"https://example.com/feed.xml","type":"rss","check_interval_minutes":30}'
```

Deleting a source is a soft delete: it disables collection while preserving articles and history.
Re-enable it using `PATCH` with `{"is_active":true}`.

## API

- `GET|POST /api/v1/sources`
- `GET|PATCH|DELETE /api/v1/sources/{id}`
- `POST /api/v1/sources/{id}/collect`
- `GET /api/v1/articles` and `GET /api/v1/articles/{id}`
- `GET /api/v1/collection-logs`
- `GET /health`

Article listing accepts all specified source/category/language/status and date filters, plus
`limit`, `offset`, `sort_by`, and `sort_order`. Default order is
`collected_at DESC, id DESC`.

## Development and tests

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
ruff check .
pytest tests/unit
```

Integration tests require an isolated PostgreSQL database through `TEST_DATABASE_URL`. Parsing
tests use fixed fixtures and never depend on live news sites.

```bash
TEST_DATABASE_URL=postgresql+asyncpg://news:password@localhost:5432/news_test pytest -m integration
```

## Operations

Run one migration job per release before rolling replicas. Multiple workers are safe: queued rows
use `FOR UPDATE SKIP LOCKED`, inserts are atomic, and advisory locks prevent concurrent collection
of the same source. Logs omit headers and adapter settings so resolved credentials are not emitted.
