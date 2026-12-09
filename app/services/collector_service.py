import asyncio
import hashlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.collectors import COLLECTORS
from app.collectors.base import NotModified
from app.config import Settings, get_settings
from app.database.models import CollectionLog, LogStatus, NewsSource, SystemSetting
from app.schemas.articles import NewsArticle
from app.services.classifier import NewsClassifier
from app.services.deduplicator import NewsDeduplicator
from app.services.normalizer import NewsNormalizer

logger = logging.getLogger(__name__)


def advisory_key(value: uuid.UUID) -> int:
    return int.from_bytes(hashlib.sha256(value.bytes).digest()[:8], "big", signed=True)


def safe_error_summary(exc: Exception) -> str:
    """Return useful diagnostics without URLs, headers, bodies, or resolved secrets."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPStatusError: upstream returned {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "TimeoutException: upstream request timed out"
    if isinstance(exc, httpx.NetworkError):
        return f"{type(exc).__name__}: upstream network failure"
    return f"{type(exc).__name__}: collection failed"


class CollectorService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings | None = None,
        client_factory: Callable[..., httpx.AsyncClient] = httpx.AsyncClient,
    ):
        self.sessions = sessions
        self.settings = settings or get_settings()
        self.semaphore = asyncio.Semaphore(self.settings.http_max_connections)
        self.normalizer = NewsNormalizer()
        self.classifier = NewsClassifier()
        self.deduplicator = NewsDeduplicator()
        self.client_factory = client_factory

    async def refresh_settings(self) -> None:
        async with self.sessions() as session:
            overrides = (
                await session.scalar(
                    select(SystemSetting.value).where(SystemSetting.key == "external_http")
                )
                or {}
            )
        previous_limit = self.settings.http_max_connections
        self.settings = Settings.model_validate({**self.settings.model_dump(), **overrides})
        if previous_limit != self.settings.http_max_connections:
            self.semaphore = asyncio.Semaphore(self.settings.http_max_connections)

    async def collect_all(self) -> dict[uuid.UUID, bool]:
        """Collect active sources with bounded fan-out; isolate source failures."""
        async with self.sessions() as session:
            ids = list(await session.scalars(select(NewsSource.id).where(NewsSource.is_active)))
        gate = asyncio.Semaphore(self.settings.http_max_connections)

        async def run(source_id: uuid.UUID) -> tuple[uuid.UUID, bool]:
            async with gate:
                try:
                    return source_id, await self.collect_source(source_id)
                except Exception as exc:
                    logger.error(
                        "Collection failed for source %s: %s", source_id, type(exc).__name__
                    )
                    return source_id, False

        return dict(await asyncio.gather(*(run(source_id) for source_id in ids)))

    async def collect_source(
        self,
        source_id: uuid.UUID,
        operation_id: uuid.UUID | None = None,
        *,
        scheduled: bool = False,
    ) -> bool:
        await self.refresh_settings()
        async with (
            self.sessions.kw["bind"].connect() as connection,
            self.sessions(bind=connection) as session,
        ):
            locked = (
                await session.execute(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": advisory_key(source_id)}
                )
            ).scalar_one()
            if not locked:
                if operation_id:
                    operation = await session.get(CollectionLog, operation_id)
                    if operation:
                        operation.status = LogStatus.queued
                        await session.commit()
                return False
            try:
                if scheduled:
                    source = await session.get(NewsSource, source_id)
                    if source is None or not source.is_active:
                        return False
                    if source.last_checked_at and source.last_checked_at + timedelta(
                        minutes=source.check_interval_minutes
                    ) > datetime.now(UTC):
                        return False
                return await self._run(session, source_id, operation_id)
            finally:
                await session.rollback()
                await session.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": advisory_key(source_id)}
                )
                await session.commit()

    async def _run(
        self, session: AsyncSession, source_id: uuid.UUID, operation_id: uuid.UUID | None
    ) -> bool:
        source = await session.get(NewsSource, source_id)
        if source is None or not source.is_active:
            if operation_id:
                operation = await session.get(CollectionLog, operation_id)
                if operation:
                    operation.status = LogStatus.failed
                    operation.finished_at = datetime.now(UTC)
                    operation.error_message = "source_disabled"
                    await session.commit()
            return False
        now = datetime.now(UTC)
        log = await session.get(CollectionLog, operation_id) if operation_id else None
        if log is None:
            log = CollectionLog(source_id=source_id, status=LogStatus.running, started_at=now)
            session.add(log)
        else:
            log.status, log.started_at = LogStatus.running, now
        await session.commit()
        requested_feed = source.url, source.type
        try:
            timeout = httpx.Timeout(self.settings.http_timeout_seconds)
            limits = httpx.Limits(max_connections=self.settings.http_max_connections)
            async with self.client_factory(
                timeout=timeout, limits=limits, trust_env=False
            ) as client:
                collector = COLLECTORS[source.type](source, client, self.settings, self.semaphore)
                try:
                    raw_articles, response = await collector.collect()
                except NotModified:
                    raw_articles, response = [], None
            await session.refresh(source, with_for_update=True)
            if not source.is_active or (source.url, source.type) != requested_feed:
                log.status, log.error_message = LogStatus.failed, "source_changed"
                return False
            log.fetched_count = len(raw_articles)
            for raw in raw_articles:
                try:
                    data = await asyncio.to_thread(self.normalizer.normalize, raw)
                    self.classifier.classify(
                        data, source_language=source.language, source_category=source.category
                    )
                    article = NewsArticle(source_id=source.id, **data)
                    values = article.model_dump(mode="python")
                    values["url"] = str(article.url)
                    values["canonical_url"] = str(article.canonical_url)
                    values["image_url"] = str(article.image_url) if article.image_url else None
                    async with session.begin_nested():
                        inserted = await self.deduplicator.insert(session, values)
                    if inserted:
                        log.inserted_count += 1
                    else:
                        log.duplicate_count += 1
                except Exception as exc:
                    log.error_count += 1
                    logger.warning(
                        "Article rejected for source %s: %s", source.id, type(exc).__name__
                    )
            source.last_checked_at = now
            source.last_success_at = now
            source.consecutive_errors = 0
            if response and not log.error_count:
                source.etag = response.headers.get("etag")
                source.last_modified = response.headers.get("last-modified")
            log.status = LogStatus.partial if log.error_count else LogStatus.success
            return True
        except Exception as exc:
            await session.rollback()
            await session.refresh(source, with_for_update=True)
            await session.refresh(log)
            if source.is_active and (source.url, source.type) == requested_feed:
                source.last_checked_at = now
                source.consecutive_errors += 1
            log.status = LogStatus.failed
            log.error_count += 1
            log.error_message = safe_error_summary(exc)
            logger.error("Collection failed for source %s: %s", source.id, safe_error_summary(exc))
            return False
        finally:
            log.finished_at = datetime.now(UTC)
            await session.commit()
