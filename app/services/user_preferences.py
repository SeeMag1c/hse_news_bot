import re
import uuid
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.models import Category, User, UserCategory, UserSchedule, UserSettings
from app.database.repositories.storage import UserRepository


def validate_zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError(
            "Укажите существующий часовой пояс IANA, например Europe/Moscow."
        ) from None
    return value


def parse_times(value: str) -> list[str]:
    parts = [part.strip() for part in value.split(",")]
    if not 1 <= len(parts) <= 8 or any(
        not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", part) for part in parts
    ):
        raise ValueError(
            "Введите от 1 до 8 времён в формате ЧЧ:ММ через запятую, например 09:00, 18:30."
        )
    return sorted(set(parts))


class UserPreferences:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def get(self, telegram_id: int) -> dict:
        async with self.sessions.begin() as s:
            user = await UserRepository(s).register(telegram_id)
            if not user.is_active:
                raise ValueError("Профиль отключён администратором.")
            settings = await s.scalar(select(UserSettings).where(UserSettings.user_id == user.id))
            categories = list(
                await s.scalars(
                    select(Category)
                    .where(Category.is_active)
                    .order_by(Category.sort_order, Category.name, Category.id)
                )
            )
            selected = list(
                await s.scalars(
                    select(UserCategory.category_id).where(UserCategory.user_id == user.id)
                )
            )
            schedules = list(
                await s.scalars(
                    select(UserSchedule)
                    .where(UserSchedule.user_id == user.id, UserSchedule.is_active)
                    .order_by(UserSchedule.local_time)
                )
            )
            return {
                "categories": [(str(c.id), c.name) for c in categories],
                "selected": [
                    str(c) for c in selected if c in {category.id for category in categories}
                ],
                "zone": settings.timezone,
                "enabled": settings.delivery_enabled,
                "complete": settings.onboarding_complete,
                "schedule": [
                    {
                        "time": row.local_time.strftime("%H:%M"),
                        "zone": row.timezone,
                        "days": row.weekdays,
                    }
                    for row in schedules
                ],
            }

    async def save(
        self,
        telegram_id: int,
        *,
        categories: list[str] | None = None,
        zone: str | None = None,
        days: int = 127,
        times: list[str] | None = None,
        complete: bool = False,
        enabled: bool | None = None,
    ) -> None:
        if zone is not None:
            validate_zone(zone)
        if times is not None:
            times = parse_times(",".join(times))
            if type(days) is not int or not 1 <= days <= 127 or zone is None:
                raise ValueError("Выберите дни недели и часовой пояс.")
        async with self.sessions.begin() as s:
            user = await s.scalar(
                select(User).where(User.telegram_id == telegram_id).with_for_update()
            )
            if user is None or not user.is_active:
                raise ValueError("Профиль недоступен. Выполните /start.")
            settings = await s.scalar(select(UserSettings).where(UserSettings.user_id == user.id))
            if categories is not None:
                try:
                    ids = {uuid.UUID(value) for value in categories}
                except ValueError:
                    raise ValueError("Список категорий устарел. Откройте /categories.") from None
                active = set(
                    await s.scalars(
                        select(Category.id)
                        .where(Category.id.in_(ids), Category.is_active)
                        .with_for_update()
                    )
                )
                if ids != active:
                    raise ValueError("Список категорий изменился. Откройте /categories.")
                await UserRepository(s).set_categories(user.id, list(ids))
            if times is not None:
                await s.execute(delete(UserSchedule).where(UserSchedule.user_id == user.id))
                s.add_all(
                    [
                        UserSchedule(
                            user_id=user.id,
                            local_time=time.fromisoformat(value),
                            timezone=zone,
                            weekdays=days,
                        )
                        for value in times
                    ]
                )
            if zone is not None:
                settings.timezone = zone
            if enabled is not None and enabled != settings.delivery_enabled:
                settings.delivery_enabled = enabled
                settings.delivery_enabled_since = datetime.now(UTC)
            if complete:
                settings.onboarding_complete = True

    async def delete(self, telegram_id: int) -> None:
        async with self.sessions.begin() as s:
            await s.execute(delete(User).where(User.telegram_id == telegram_id))
