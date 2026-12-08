from pydantic import BaseModel, Field

TASKS = {
    "news-processing": ("Обработка новостей", "processing_interval_minutes", 2, 1),
    "cleanup": ("Очистка данных", "cleanup_interval_minutes", 60, 2),
    "schedule-delivery": ("Проверка расписаний", "delivery_interval_minutes", 1, 3),
    "send-delivery": ("Отправка рассылок", "delivery_poll_minutes", 1, 4),
    "manual-collection": ("Очередь сбора", "manual_collection_poll_seconds", 3, 5),
    "rss-collection": ("Сбор всех RSS", None, 10, 7),
}
TASK_LABELS = {
    "classification": "Классификация",
    "summary": "Краткий пересказ",
    "duplicates": "Семантические дубли",
    "relevance": "Персонализация",
}


class SystemValues(BaseModel):
    personalization_ai_enabled: bool = False
    digest_limit: int = Field(ge=1, le=50)
    freshness_hours: int = Field(ge=1, le=720)
    retention_days: int = Field(ge=1, le=36500)
    summary_max_chars: int = Field(ge=100, le=5000)
    http_timeout_seconds: float = Field(gt=0, le=300)
    http_retries: int = Field(ge=0, le=10)
    http_max_connections: int = Field(ge=1, le=100)
    http_max_response_bytes: int = Field(ge=1024, le=20971520)
