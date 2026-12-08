"""Run after migrations: python -m app.database.initialize."""

import asyncio

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Category, SystemSetting

CATEGORIES = {
    "politics": "Политика",
    "economy": "Экономика",
    "society": "Общество",
    "technology": "Технологии",
    "science": "Наука",
    "culture": "Культура",
    "sports": "Спорт",
    "world": "Мир",
}
DEFAULTS = {
    "delivery_poll_minutes": 1,
    "cleanup_interval_minutes": 60,
    "personalization": {
        "ai_enabled": False,
        "candidate_limit": 20,
        "ai_timeout_seconds": 5,
        "cooldown_seconds": 10,
    },
    "news_processor": {
        "summary_max_chars": 600,
        "candidate_limit": 5,
        "candidate_window_hours": 48,
        "max_attempts": 5,
        "batch_size": 20,
    },
    "rss_interval_minutes": 10,
    "processing_interval_minutes": 2,
    "delivery_interval_minutes": 1,
    "digest_limit": 10,
    "freshness_hours": 24,
    "retention_days": 30,
    "timezone": "Europe/Moscow",
}


async def initialize(session: AsyncSession) -> None:
    from app.ai.prompts import restore_prompts

    await restore_prompts(session)
    for code, name in CATEGORIES.items():
        await session.execute(
            insert(Category)
            .values(code=code, name=name)
            .on_conflict_do_nothing(index_elements=["code"])
        )
    for key, value in DEFAULTS.items():
        await session.execute(
            insert(SystemSetting)
            .values(key=key, value=value)
            .on_conflict_do_nothing(index_elements=["key"])
        )


async def main() -> None:
    from app.database.session import SessionFactory, engine

    try:
        async with SessionFactory.begin() as session:
            await initialize(session)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
