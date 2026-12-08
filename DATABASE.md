# Структура базы данных

Миграция `0010` добавляет news_articles.is_excluded (boolean, default false).
Исключённые публикации сохраняют оригинал, категории, группу и историю обработки.
Признак проверяется всеми сценариями выдачи. Ручные команды планировщика используют
существующую task_logs со статусами queued/running/success/failed.

Миграция `0009` добавляет categories.sort_order (integer, default 0),
admin_sessions (хеш токена, admin_id, CSRF-токен, expires_at) и admin_login_throttle
(хеш IP, число попыток, expires_at). Сессии связаны с admins через FK CASCADE.
Администратор с is_active=false теряет доступ при следующем запросе.

Миграция `0008` добавляет `user_settings.delivery_enabled_since`, `delivery_jobs.automatic` и `delivery_history.event_id`. Частичный уникальный индекс охватывает пару `(user_id, scheduled_at)` новых автоматических заданий. Исторические задания сохраняются, а ID события остаётся в квитанции после удаления статьи.

Миграция `0007` добавляет user_settings.last_news_request_at (nullable timestamptz): время
последнего запроса новой подборки для общего PostgreSQL-ограничения частоты. Ручной просмотр
не изменяет delivery_history/delivery_jobs. Параметры персонализации находятся в system_settings.

Миграция `0006` расширяет существующие таблицы: user_settings.onboarding_complete (boolean, default false) и user_schedules.weekdays (integer, default 127, CHECK 1..127). Дни хранятся битами от понедельника (1) до воскресенья (64). Старые расписания остаются ежедневными. local_time и timezone по-прежнему описывают локальное правило, UTC-моменты будущих доставок рассчитываются отдельно.

Миграция `0005` добавляет `article_processing`: UUID id, уникальный article_id (FK CASCADE), state, attempts, next_attempt_at, lease_until, error_code, duplicate_of (FK SET NULL), created_at/updated_at. Очередь индексируется по состоянию и срокам; попытки неотрицательны. Готовность материала хранится в news_articles.status, результат — summary и news_categories; оригинальные публикации остаются в БД.

Схема PostgreSQL описывается моделями SQLAlchemy в `app/database/models.py`. Миграции Alembic `0001`–`0003` создают текущую структуру. Первые две миграции содержат базовые таблицы сбора и основной слой хранения; `0003` задаёт для новых источников интервал опроса 10 минут. Все идентификаторы — UUID, кроме Telegram ID и идентификатора сообщения Telegram. Поля `DateTime(timezone=True)` хранят абсолютное время с часовым поясом; приложение использует UTC. `user_schedules.local_time` — намеренно локальное время суток, интерпретируемое в `timezone` расписания.

## Таблицы

Миграция `0004` добавляет `ai_profiles`: task (PK), configuration_id (FK), encrypted_key (Fernet ciphertext), options (JSONB), и `ai_requests`: UUID, task (FK), модель, статус, длительность, prompt/completion/total_tokens и UTC-метки. Статистика не содержит тела запросов и ответов. API-ключ расшифровывается с мастер-ключом AI_MASTER_KEY вне БД.

| Таблица | Назначение и основные поля |
|---|---|
| `users` | Пользователь Telegram: уникальный `telegram_id`, `is_active`, `created_at`, `updated_at`. |
| `categories` | Справочник категорий: уникальный `code`, название и признак активности. |
| `user_categories` | Связь пользователя с подписанными категориями; составной первичный ключ `(user_id, category_id)`. |
| `user_settings` | Настройки пользователя: уникальный `user_id`, часовой пояс по умолчанию Europe/Moscow и `delivery_enabled`. |
| `user_schedules` | Одно время ежедневной рассылки на строку: `user_id`, `local_time`, IANA `timezone`, активность. Комбинация пользователя, времени и зоны уникальна. |
| `news_sources` | Источники RSS/API/HTML: URL, тип, категория и язык, JSONB-параметры, индивидуальный `check_interval_minutes` (default 10), активность, ETag/Last-Modified и время/счётчик ошибок сбора. |
| `news_articles` | Публикации: `source_id`, внешний ID, заголовок, оригинальный и канонический URL, описание, контент, автор, дата публикации и сбора, язык, исходная текстовая категория, изображение, хеш, статус, необязательные `summary` и `group_id`. |
| `news_categories` | Связь публикаций со справочником категорий; составной первичный ключ `(article_id, category_id)`. |
| `news_groups` | Объединение публикаций об одном событии: уникальный `event_key` и заголовок группы. |
| `collection_logs` | История сбора источника: статус, времена начала/окончания, число полученных, добавленных, повторных публикаций и ошибок, безопасное описание ошибки. |
| `delivery_jobs` | Задание рассылки пользователю и плановый UTC-момент; статус, число попыток, срок следующей попытки, lease и код ошибки. Уникальность пары `(schedule_id, scheduled_at)` защищает от дублирования планового задания. |
| `delivery_history` | Результат доставки каждой публикации внутри задания: `publication_id`, необязательный FK на статью, статус, попытки, время и ID сообщения Telegram. `(job_id, publication_id)` уникальна. При удалении статьи FK становится NULL, история сохраняется. |
| `ai_configurations` | Настройки провайдера ИИ: имя, URL, модель, активность и `secret_ref` вида `env:VARIABLE`; открытый ключ не хранится. |
| `ai_prompts` | Версии промптов: имя, номер версии и текст; пара `(name, version)` уникальна. |
| `system_settings` | Изменяемые системные параметры: уникальный ключ и типизированное JSONB-значение. |
| `task_logs` | Состояние фоновых задач: тип, статус, число попыток, безопасный код ошибки и время завершения. |
| `admins` | Учётные записи администраторов: уникальный логин, хеш пароля и активность. |
| `audit_logs` | Действия администратора: необязательная ссылка на администратора, действие и UUID целевого объекта. Секреты и содержимое материалов сюда помещать нельзя. |

У таблиц, унаследовавших общую модель `Entity`, есть UUID `id` и UTC-поля `created_at`/`updated_at`; таблицы-связки `user_categories` и `news_categories` используют составные первичные ключи. Счётчики попыток ограничены значениями не меньше нуля, а статусы заданий проверяются ограничениями БД.

## Связи и удаление

```mermaid
erDiagram
  USERS ||--|| USER_SETTINGS : has
  USERS ||--o{ USER_SCHEDULES : schedules
  USERS ||--o{ DELIVERY_JOBS : receives
  USERS ||--o{ USER_CATEGORIES : selects
  CATEGORIES ||--o{ USER_CATEGORIES : selected_by
  CATEGORIES ||--o{ NEWS_CATEGORIES : labels
  NEWS_SOURCES ||--o{ NEWS_ARTICLES : publishes
  NEWS_ARTICLES ||--o{ NEWS_CATEGORIES : classified_as
  NEWS_GROUPS o|--o{ NEWS_ARTICLES : groups
  USER_SCHEDULES o|--o{ DELIVERY_JOBS : triggers
  DELIVERY_JOBS ||--o{ DELIVERY_HISTORY : contains
  NEWS_ARTICLES o|--o{ DELIVERY_HISTORY : delivered
  ADMINS o|--o{ AUDIT_LOGS : performs
```

Удаление пользователя удаляет его настройки, расписания и задания; связи категорий также удаляются при удалении пользователя или категории. Удаление источника удаляет его публикации и журналы сбора. Удаление публикации очищает её связи категорий, а в истории доставки сохраняет запись с `article_id = NULL`. Удаление группы оставляет публикации без группы. Удаление администратора сохраняет аудит, обнуляя `admin_id`.

## Индексы и дедупликация

- `users.telegram_id`, `categories.code`, настройки системы по `key`, администраторы по `login` и группы по `event_key` уникальны.
- Публикация уникальна по `canonical_url`, по `(source_id, content_hash)` и, если внешний ID задан, по `(source_id, external_id)` через частичный индекс.
- Поиск публикаций ускоряют индексы по источнику, времени публикации/сбора, исходной категории, языку, статусу и группе.
- Очередь рассылок индексирована по `(status, next_attempt_at, lease_until)`; также индексируются пользователь задания и связи истории.
- Типизированные PostgreSQL Enum используются для типа источника (`rss`, `api`, `html`), статуса публикации (`new`, `processed`, `rejected`) и журнала сбора (`queued`, `running`, `success`, `partial`, `failed`).

`news_articles.category` и `news_sources.category` — исходные строковые поля существующего сборщика; `news_categories` — отдельная нормализованная связь с каталогом. Автоматического переноса старых строк в справочник модель не выполняет. Адреса лент и изменяемые параметры источника хранятся в БД, а реальные секреты — вне неё.

## Инициализация и миграции

Применить схему: `python -m alembic upgrade head`. Добавить стартовые категории и параметры без перезаписи существующих значений: `python -m app.database.initialize`. Эта процедура идемпотентна. Интеграционные тесты используют отдельный PostgreSQL через `TEST_DATABASE_URL` и пересоздают его таблицы; рабочую БД для них указывать нельзя.
