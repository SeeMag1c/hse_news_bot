"""Async persistence contracts. The caller owns commit/rollback boundaries."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import models as m


class Repository[T: m.Base]:
    def __init__(self, session: AsyncSession, model: type[T]):
        self.session, self.model = session, model

    async def get(self, identity: Any) -> T | None:
        return await self.session.get(self.model, identity)

    async def list(self, *, limit: int = 100, offset: int = 0) -> list[T]:
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid pagination")
        return list(
            await self.session.scalars(
                select(self.model)
                .order_by(*self.model.__table__.primary_key)
                .limit(limit)
                .offset(offset)
            )
        )

    async def add(self, **values: Any) -> T:
        item = self.model(**values)
        self.session.add(item)
        await self.session.flush()
        return item

    async def change(self, identity: Any, **values: Any) -> T | None:
        item = await self.get(identity)
        if item is None:
            return None
        allowed = {
            column.key
            for column in self.model.__table__.columns
            if not column.primary_key and column.key not in {"created_at", "updated_at"}
        }
        if values.keys() - allowed:
            raise ValueError("Unknown or immutable fields")
        for key, value in values.items():
            setattr(item, key, value)
        await self.session.flush()
        return item

    async def remove(self, identity: Any) -> bool:
        item = await self.get(identity)
        if item is None:
            return False
        await self.session.delete(item)
        await self.session.flush()
        return True


class UserRepository(Repository[m.User]):
    def __init__(self, session: AsyncSession):
        super().__init__(session, m.User)

    async def register(self, telegram_id: int) -> m.User:
        await self.session.execute(
            insert(m.User)
            .values(telegram_id=telegram_id)
            .on_conflict_do_nothing(index_elements=["telegram_id"])
        )
        user = (
            await self.session.scalars(select(m.User).where(m.User.telegram_id == telegram_id))
        ).one()
        await self.session.execute(
            insert(m.UserSettings)
            .values(user_id=user.id)
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
        return user

    async def set_categories(self, user_id: uuid.UUID, category_ids: list[uuid.UUID]) -> None:
        # Serialize competing replacements for the same user.
        await self.session.execute(select(m.User.id).where(m.User.id == user_id).with_for_update())
        await self.session.execute(delete(m.UserCategory).where(m.UserCategory.user_id == user_id))
        for category_id in set(category_ids):
            await self.session.execute(
                insert(m.UserCategory).values(user_id=user_id, category_id=category_id)
            )


class SettingsRepository(Repository[m.SystemSetting]):
    def __init__(self, session: AsyncSession):
        super().__init__(session, m.SystemSetting)

    async def set(self, key: str, value: Any) -> None:
        await self.session.execute(
            insert(m.SystemSetting)
            .values(key=key, value=value)
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"value": value, "updated_at": datetime.now(UTC)},
            )
        )


class DeliveryJobRepository(Repository[m.DeliveryJob]):
    def __init__(self, session: AsyncSession):
        super().__init__(session, m.DeliveryJob)

    async def claim(
        self, now: datetime, *, limit: int = 20, lease_seconds: int = 120
    ) -> list[m.DeliveryJob]:
        if now.tzinfo is None or limit < 1 or lease_seconds < 1:
            raise ValueError("Aware timestamp and positive limits required")
        query = (
            select(m.DeliveryJob)
            .where(
                or_(
                    (m.DeliveryJob.status == "queued") & (m.DeliveryJob.next_attempt_at <= now),
                    (m.DeliveryJob.status == "running") & (m.DeliveryJob.lease_until <= now),
                )
            )
            .order_by(m.DeliveryJob.next_attempt_at, m.DeliveryJob.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        jobs = list(await self.session.scalars(query))
        for job in jobs:
            job.status = "running"
            job.attempts += 1
            job.lease_until = now + timedelta(seconds=lease_seconds)
            job.lease_token = uuid.uuid4()
        await self.session.flush()
        return jobs

    async def finish(
        self, job_id: uuid.UUID, token: uuid.UUID, now: datetime, *, success: bool
    ) -> bool:
        result = await self.session.execute(
            update(m.DeliveryJob)
            .where(
                m.DeliveryJob.id == job_id,
                m.DeliveryJob.lease_token == token,
                m.DeliveryJob.status == "running",
                m.DeliveryJob.lease_until > now,
            )
            .values(status="sent" if success else "failed", lease_token=None, lease_until=None)
        )
        return result.rowcount == 1


class Repositories:
    """One generic CRUD repository per table, with specialized operations where needed."""

    def __init__(self, session: AsyncSession):
        self.tables = {
            mapper.local_table.name: Repository(session, mapper.class_)
            for mapper in m.Base.registry.mappers
        }
        self.users = UserRepository(session)
        self.settings = SettingsRepository(session)
        self.delivery_jobs = DeliveryJobRepository(session)
