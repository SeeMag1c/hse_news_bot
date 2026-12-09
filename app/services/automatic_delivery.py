import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.models import (
    Category,
    DeliveryHistory,
    DeliveryJob,
    NewsArticle,
    SystemSetting,
    User,
    UserCategory,
    UserSchedule,
    UserSettings,
)
from app.database.repositories.storage import SettingsRepository
from app.scheduler.calendar import due_slots
from app.services.news_presentation import format_news
from app.services.personalization import PersonalizationService

WINDOW = timedelta(hours=24)
LEASE = timedelta(minutes=2)
MAX_ATTEMPTS = 5
PAUSE_KEY = "telegram_delivery_paused_until"


class Messenger(Protocol):
    async def send(self, telegram_id: int, content: str, url: str) -> int: ...


class AutomaticDelivery:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], messenger: Messenger):
        self.sessions = sessions
        self.messenger = messenger
        self.personalization = PersonalizationService(sessions)

    async def enqueue(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        async with self.sessions.begin() as s:
            rows = await s.execute(
                select(UserSchedule, UserSettings.delivery_enabled_since)
                .join(User, User.id == UserSchedule.user_id)
                .join(UserSettings, UserSettings.user_id == User.id)
                .where(
                    User.is_active,
                    UserSchedule.is_active,
                    UserSettings.delivery_enabled,
                    select(1)
                    .select_from(UserCategory)
                    .join(Category)
                    .where(UserCategory.user_id == User.id, Category.is_active)
                    .exists(),
                )
                .order_by(User.id, UserSchedule.id)
                .with_for_update(of=User, skip_locked=True)
            )
            for schedule, enabled_since in rows:
                try:
                    zone = ZoneInfo(schedule.timezone)
                except (ValueError, ZoneInfoNotFoundError):
                    continue
                start = max(now - WINDOW, schedule.updated_at, enabled_since or schedule.created_at)
                for instant in due_slots(start, now, schedule.local_time, schedule.weekdays, zone):
                    await s.execute(
                        insert(DeliveryJob)
                        .values(
                            automatic=True,
                            user_id=schedule.user_id,
                            schedule_id=schedule.id,
                            scheduled_at=instant,
                            next_attempt_at=instant,
                        )
                        .on_conflict_do_nothing()
                    )

    async def claim(self) -> tuple[uuid.UUID, uuid.UUID] | None:
        now = datetime.now(UTC)
        async with self.sessions.begin() as s:
            available = or_(
                DeliveryJob.status == "queued",
                and_(DeliveryJob.status == "running", DeliveryJob.lease_until <= now),
            )
            expired = await s.scalars(
                update(DeliveryJob)
                .where(
                    DeliveryJob.automatic,
                    available,
                    or_(
                        DeliveryJob.scheduled_at < now - WINDOW,
                        DeliveryJob.attempts >= MAX_ATTEMPTS,
                    ),
                )
                .values(
                    status="failed",
                    error_code="expired_or_attempts_exhausted",
                    lease_token=None,
                    lease_until=None,
                )
                .returning(DeliveryJob.id)
            )
            expired_ids = list(expired)
            if expired_ids:
                await s.execute(
                    update(DeliveryHistory)
                    .where(
                        DeliveryHistory.job_id.in_(expired_ids), DeliveryHistory.status == "queued"
                    )
                    .values(status="failed")
                )
            job = await s.scalar(
                select(DeliveryJob)
                .where(DeliveryJob.automatic, available, DeliveryJob.next_attempt_at <= now)
                .order_by(DeliveryJob.scheduled_at, DeliveryJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            if job.status == "running":
                job.error_code = "interrupted_attempt"
            job.status = "running"
            job.attempts += 1
            job.lease_token = uuid.uuid4()
            job.lease_until = now + LEASE
            return job.id, job.lease_token

    async def _owned(
        self, s: AsyncSession, job_id: uuid.UUID, token: uuid.UUID
    ) -> DeliveryJob | None:
        return await s.scalar(
            select(DeliveryJob)
            .where(
                DeliveryJob.id == job_id,
                DeliveryJob.status == "running",
                DeliveryJob.lease_token == token,
                DeliveryJob.lease_until > datetime.now(UTC),
            )
            .with_for_update()
        )

    async def _recipient(self, s: AsyncSession, job: DeliveryJob) -> tuple[int, str] | None:
        row = (
            await s.execute(
                select(User.telegram_id, UserSettings.timezone)
                .join(UserSettings, UserSettings.user_id == User.id)
                .join(UserSchedule, UserSchedule.user_id == User.id)
                .where(
                    User.id == job.user_id,
                    User.is_active,
                    UserSettings.delivery_enabled,
                    UserSchedule.id == job.schedule_id,
                    UserSchedule.is_active,
                    UserSchedule.updated_at <= job.scheduled_at,
                    or_(
                        UserSettings.delivery_enabled_since.is_(None),
                        UserSettings.delivery_enabled_since <= job.scheduled_at,
                    ),
                )
            )
        ).one_or_none()
        return tuple(row) if row else None

    @staticmethod
    def _finish(job: DeliveryJob, status: str, error: str | None = None) -> None:
        job.status, job.lease_until, job.lease_token = status, None, None
        if error is not None:
            job.error_code = error

    async def _cancel(self, s: AsyncSession, job: DeliveryJob) -> None:
        self._finish(job, "cancelled", "schedule_changed")
        await s.execute(
            update(DeliveryHistory)
            .where(DeliveryHistory.job_id == job.id, DeliveryHistory.status == "queued")
            .values(status="failed")
        )

    async def drain(self, limit: int = 20) -> None:
        async with self.sessions() as s:
            paused = await s.scalar(
                select(SystemSetting.value).where(SystemSetting.key == PAUSE_KEY)
            )
        if type(paused) in (float, int) and paused > datetime.now(UTC).timestamp():
            return
        for _ in range(limit):
            claim = await self.claim()
            if not claim or await self.deliver(*claim):
                break

    async def deliver(self, job_id: uuid.UUID, token: uuid.UUID) -> bool:
        """Return True when Telegram requested that the worker pause sends."""
        try:
            return await self._deliver(job_id, token)
        except Exception as exc:
            return await self._failure(job_id, token, exc)

    async def _deliver(self, job_id: uuid.UUID, token: uuid.UUID) -> bool:
        async with self.sessions.begin() as s:
            job = await self._owned(s, job_id, token)
            if job is None:
                return False
            recipient = await self._recipient(s, job)
            if recipient is None:
                await self._cancel(s, job)
                return False
            user_id = job.user_id
            has_items = await s.scalar(
                select(DeliveryHistory.id).where(DeliveryHistory.job_id == job_id).limit(1)
            )
        telegram_id, _ = recipient
        if not has_items:
            items = await self.personalization.scheduled(telegram_id, user_id)
            async with self.sessions.begin() as s:
                job = await self._owned(s, job_id, token)
                if job is None:
                    return False
                if not items:
                    self._finish(job, "cancelled", "no_new_publications")
                    return False
                for item in items:
                    article = await s.get(NewsArticle, item.id)
                    if article:
                        s.add(
                            DeliveryHistory(
                                job_id=job_id,
                                article_id=item.id,
                                publication_id=item.id,
                                event_id=article.group_id or article.id,
                            )
                        )

        while True:
            async with self.sessions.begin() as s:
                job = await self._owned(s, job_id, token)
                if job is None:
                    return False
                recipient = await self._recipient(s, job)
                if recipient is None:
                    await self._cancel(s, job)
                    return False
                item = await s.scalar(
                    select(DeliveryHistory)
                    .outerjoin(NewsArticle, NewsArticle.id == DeliveryHistory.article_id)
                    .where(DeliveryHistory.job_id == job_id, DeliveryHistory.status == "queued")
                    .order_by(
                        func.coalesce(NewsArticle.published_at, NewsArticle.collected_at)
                        .desc()
                        .nulls_last(),
                        DeliveryHistory.publication_id.desc(),
                    )
                    .limit(1)
                )
                if item is None:
                    sent = await s.scalar(
                        select(DeliveryHistory.id)
                        .where(DeliveryHistory.job_id == job_id, DeliveryHistory.status == "sent")
                        .limit(1)
                    )
                    self._finish(
                        job,
                        "sent" if sent else "cancelled",
                        None if sent else "no_new_publications",
                    )
                    return False
                receipt_id, article_id = item.id, item.article_id
            telegram_id, zone = recipient
            current = (
                await self.personalization.current(telegram_id, [article_id], representative=False)
                if article_id
                else []
            )
            async with self.sessions.begin() as s:
                job = await self._owned(s, job_id, token)
                if job is None:
                    return False
                if await self._recipient(s, job) is None:
                    await self._cancel(s, job)
                    return False
                item = await s.get(DeliveryHistory, receipt_id)
                if not current or await self._already_sent(s, job, item):
                    item.status = "failed"
                    continue
                item.attempts += 1
                job.lease_until = datetime.now(UTC) + LEASE
            async with asyncio.timeout(25):
                message_id = await self.messenger.send(
                    telegram_id, format_news(current[0], zone), current[0].url
                )
            async with self.sessions.begin() as s:
                job = await self._owned(s, job_id, token)
                if job is None:
                    return False
                item = await s.get(DeliveryHistory, receipt_id)
                item.status = "sent"
                item.telegram_message_id = message_id
                item.delivered_at = datetime.now(UTC)

    async def _already_sent(self, s: AsyncSession, job: DeliveryJob, item: DeliveryHistory) -> bool:
        group_id = await s.scalar(
            select(NewsArticle.group_id).where(NewsArticle.id == item.article_id)
        )
        return bool(
            await s.scalar(
                select(DeliveryHistory.id)
                .join(DeliveryJob)
                .outerjoin(NewsArticle, NewsArticle.id == DeliveryHistory.article_id)
                .where(
                    DeliveryJob.user_id == job.user_id,
                    DeliveryHistory.status == "sent",
                    or_(
                        DeliveryHistory.publication_id == item.publication_id,
                        DeliveryHistory.event_id == (group_id or item.event_id),
                        and_(
                            NewsArticle.group_id.is_not(None),
                            NewsArticle.group_id == (group_id or item.event_id),
                        ),
                    ),
                )
                .limit(1)
            )
        )

    async def _failure(self, job_id: uuid.UUID, token: uuid.UUID, exc: Exception) -> bool:
        limited = isinstance(exc, TelegramRetryAfter)
        async with self.sessions.begin() as s:
            if limited:
                pause = datetime.now(UTC) + timedelta(seconds=max(1, exc.retry_after))
                await SettingsRepository(s).set(PAUSE_KEY, pause.timestamp())
            job = await self._owned(s, job_id, token)
            if job is None:
                return limited
            blocked = isinstance(exc, TelegramForbiddenError)
            if blocked:
                await s.execute(
                    update(UserSettings)
                    .where(UserSettings.user_id == job.user_id)
                    .values(delivery_enabled=False, delivery_enabled_since=datetime.now(UTC))
                )
            if blocked or isinstance(exc, TelegramBadRequest) or job.attempts >= MAX_ATTEMPTS:
                self._finish(job, "failed", "telegram_blocked" if blocked else type(exc).__name__)
                await s.execute(
                    update(DeliveryHistory)
                    .where(DeliveryHistory.job_id == job_id, DeliveryHistory.status == "queued")
                    .values(status="failed")
                )
            else:
                self._finish(job, "queued", type(exc).__name__)
                delay = exc.retry_after if limited else min(3600, 30 * 2 ** (job.attempts - 1))
                job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=max(1, delay))
        return limited
