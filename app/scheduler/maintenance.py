import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.models import (
    AdminSession,
    CollectionLog,
    DeliveryJob,
    LoginThrottle,
    NewsArticle,
    NewsGroup,
    SystemSetting,
    TaskLog,
)

logger = logging.getLogger(__name__)


class Maintenance:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def run(
        self, key: int, name: str, action: Callable[[], Awaitable[object]]
    ) -> bool | None:
        async with self.sessions.kw["bind"].connect() as conn:
            locked = await conn.scalar(
                text("SELECT pg_try_advisory_lock(813947, :key)"), {"key": key}
            )
            try:
                await conn.commit()
                if not locked:
                    return
                async with self.sessions.begin() as s:
                    await s.execute(
                        update(TaskLog)
                        .where(TaskLog.task_type == name, TaskLog.status == "running")
                        .values(
                            status="failed", error_code="interrupted", finished_at=datetime.now(UTC)
                        )
                    )
                    log = TaskLog(task_type=name, status="running", attempts=1)
                    s.add(log)
                    await s.flush()
                    identity = log.id
                error = None
                try:
                    await action()
                except Exception as exc:
                    error = type(exc).__name__
                    logger.error("Background task %s failed: %s", name, error)
                async with self.sessions.begin() as s:
                    await s.execute(
                        update(TaskLog)
                        .where(TaskLog.id == identity)
                        .values(
                            status="failed" if error else "success",
                            error_code=error,
                            finished_at=datetime.now(UTC),
                        )
                    )
                return error is None
            finally:
                if locked:
                    await conn.rollback()
                    await conn.execute(
                        text("SELECT pg_advisory_unlock(813947, :key)"), {"key": key}
                    )
                    await conn.commit()

    async def cleanup(self) -> None:
        async with self.sessions.begin() as s:
            await s.execute(delete(AdminSession).where(AdminSession.expires_at < datetime.now(UTC)))
            await s.execute(
                delete(LoginThrottle).where(LoginThrottle.expires_at < datetime.now(UTC))
            )
            retention = await s.scalar(
                select(SystemSetting.value).where(SystemSetting.key == "retention_days")
            )
            days = retention if type(retention) is int and retention >= 1 else 30
            cutoff = datetime.now(UTC) - timedelta(days=min(days, 36500))
            await s.execute(delete(NewsArticle).where(NewsArticle.collected_at < cutoff))
            await s.execute(
                delete(NewsGroup).where(
                    ~select(NewsArticle.id).where(NewsArticle.group_id == NewsGroup.id).exists()
                )
            )
            await s.execute(
                delete(DeliveryJob).where(
                    DeliveryJob.scheduled_at < cutoff,
                    DeliveryJob.status.in_(["sent", "failed", "cancelled"]),
                )
            )
            await s.execute(delete(CollectionLog).where(CollectionLog.finished_at < cutoff))
            await s.execute(delete(TaskLog).where(TaskLog.finished_at < cutoff))
