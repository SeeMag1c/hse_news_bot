import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand, CallbackQuery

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


async def log_action(handler, event, data):
    # Use the matched handler, never the message text, arguments or button token.
    name = data["handler"].callback.__name__
    if isinstance(event, CallbackQuery):
        parts = (event.data or "").split(":", 3)
        action = parts[2] if len(parts) >= 3 else ""
        if action in {
            "page", "sources", "category", "categories", "cat", "next", "prev", "topics", "all", "none", "weekdays",
            "cancel", "save", "zone", "day", "daily", "time", "enable", "delete", "confirm",
        }:
            name = f"button:{action}"
    elif name in {"start", "news", "categories", "schedule", "settings", "cancel", "help_message"}:
        name = "/" + name.removesuffix("_message")
    user = event.from_user
    logging.getLogger("telegram.access").info("user_id=%s %s", user.id if user else "-", name)
    return await handler(event, data)


def dispatcher(preferences: UserPreferences) -> Dispatcher:
    dp = Dispatcher(
        storage=MemoryStorage(), events_isolation=SimpleEventIsolation(), preferences=preferences
    )
    dp.message.middleware(log_action)
    dp.callback_query.middleware(log_action)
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
                    ("news", "Моя лента"),
                    ("topics", "Читать по темам"),
                    ("categories", "Изменить подписки"),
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
