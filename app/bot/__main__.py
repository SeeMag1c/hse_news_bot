import asyncio

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand

from app.ai.client import AIClient
from app.ai.storage import AIStore
from app.bot.news import NewsJobs, build_news_router
from app.bot.ui import build_router
from app.config import get_settings
from app.database.session import SessionFactory, engine
from app.logging_setup import configure_logging
from app.runtime_health import heartbeat
from app.services.personalization import PersonalizationService
from app.services.user_preferences import UserPreferences


def dispatcher(preferences: UserPreferences) -> Dispatcher:
    dp = Dispatcher(
        storage=MemoryStorage(), events_isolation=SimpleEventIsolation(), preferences=preferences
    )
    jobs = NewsJobs()
    dp["news_jobs"] = jobs
    dp.include_router(
        build_news_router(
            PersonalizationService(preferences.sessions, AIClient(AIStore(preferences.sessions))),
            preferences,
            jobs,
            dp.fsm.events_isolation,
        )
    )
    dp.include_router(build_router())
    dp.shutdown.register(jobs.close)
    return dp


async def main() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        raise RuntimeError("Задайте TELEGRAM_BOT_TOKEN в окружении.")
    bot = Bot(settings.telegram_bot_token.get_secret_value())
    try:
        await bot.set_my_commands(
            [
                BotCommand(command=cmd, description=label)
                for cmd, label in [
                    ("start", "Начать"),
                    ("news", "Получить новости"),
                    ("categories", "Категории"),
                    ("schedule", "Расписание"),
                    ("settings", "Настройки"),
                    ("help", "Помощь"),
                ]
            ]
        )
        async with heartbeat():
            await dispatcher(UserPreferences(SessionFactory)).start_polling(bot)
    finally:
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    configure_logging(get_settings().log_level)
    asyncio.run(main())
