import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.client import AIClient
from app.ai.contracts import AIError, PublicNews, Task
from app.database.models import (
    ArticleProcessing,
    ArticleStatus,
    Category,
    NewsArticle,
    NewsCategory,
    NewsGroup,
    SystemSetting,
)
from app.schemas.articles import NewsArticle as ArticleSchema
from app.schemas.articles import RawArticle
from app.services.collector_service import advisory_key
from app.services.normalizer import NewsNormalizer
from app.services.processor_rules import ProcessorOptions, short_excerpt, validate_summary, words

logger = logging.getLogger(__name__)
GROUP_LOCK = 813946
LOCAL_LIMITS = ("usage_limit", "concurrency_limit")
DEFERRED = (*LOCAL_LIMITS, "http_429", "provider_cooldown")


class NewsProcessor:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], ai: AIClient):
        self.sessions, self.ai = sessions, ai

    async def options(self) -> ProcessorOptions:
        async with self.sessions() as s:
            values = await s.scalar(
                select(SystemSetting.value).where(SystemSetting.key == "news_processor")
            )
        return ProcessorOptions.model_validate(values or {})

    async def run_batch(self) -> int:
        opt = await self.options()
        now = datetime.now(UTC)
        async with self.sessions.begin() as s:
            await s.execute(
                update(ArticleProcessing)
                .where(
                    ArticleProcessing.state == "running",
                    ArticleProcessing.lease_until <= now,
                    ArticleProcessing.attempts >= opt.max_attempts,
                )
                .values(state="failed", error_code="attempts_exhausted", lease_until=None)
            )
            await s.execute(
                insert(ArticleProcessing)
                .from_select(
                    ["article_id", "id"],
                    # Cleanup can delete expired articles concurrently with this insert.
                    select(NewsArticle.id, NewsArticle.id)
                    .where(
                        NewsArticle.status == ArticleStatus.new,
                        ~select(ArticleProcessing.id)
                        .where(ArticleProcessing.article_id == NewsArticle.id)
                        .exists(),
                    )
                    .with_for_update(read=True, key_share=True, skip_locked=True),
                )
                .on_conflict_do_nothing(index_elements=["article_id"])
            )
            now = datetime.now(UTC)
            ids = list(
                await s.scalars(
                    select(ArticleProcessing.article_id)
                    .join(NewsArticle, NewsArticle.id == ArticleProcessing.article_id)
                    .where(
                        NewsArticle.status == ArticleStatus.new,
                        or_(
                            ArticleProcessing.attempts < opt.max_attempts,
                            # Legacy jobs lost attempts before a request even left the process.
                            (ArticleProcessing.state == "failed")
                            & ArticleProcessing.error_code.in_(LOCAL_LIMITS),
                        ),
                        or_(
                            (ArticleProcessing.state.in_(["queued", "failed"]))
                            & (ArticleProcessing.next_attempt_at <= now),
                            (ArticleProcessing.state == "running")
                            & (ArticleProcessing.lease_until <= now),
                        ),
                    )
                    .order_by(
                        func.coalesce(NewsArticle.published_at, NewsArticle.collected_at).desc(),
                        ArticleProcessing.next_attempt_at,
                        ArticleProcessing.article_id,
                    )
                    .limit(opt.batch_size)
                )
            )
        count = 0
        for identity in ids:
            outcome = await self._process(identity)
            if outcome is None:
                break
            count += outcome
        return count

    async def retry(self, identity: uuid.UUID, *, force: bool = False) -> bool:
        if force:
            async with (
                self.sessions.kw["bind"].connect() as conn,
                self.sessions(bind=conn) as session,
            ):
                key = advisory_key(identity)
                if not await session.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}):
                    return False
                try:
                    article = await session.get(NewsArticle, identity)
                    if article is None:
                        return False
                    await session.execute(
                        insert(ArticleProcessing)
                        .values(article_id=identity)
                        .on_conflict_do_nothing(index_elements=["article_id"])
                    )
                    job = await session.scalar(
                        select(ArticleProcessing)
                        .where(ArticleProcessing.article_id == identity)
                        .with_for_update()
                    )
                    job.state, job.attempts, job.next_attempt_at = "queued", 0, datetime.now(UTC)
                    job.error_code, job.lease_until, job.duplicate_of = None, None, None
                    article.status = ArticleStatus.new
                    await session.commit()
                    return True
                finally:
                    await session.rollback()
                    await session.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                    await session.commit()
        async with self.sessions.begin() as s:
            job = await s.scalar(
                select(ArticleProcessing)
                .where(ArticleProcessing.article_id == identity)
                .with_for_update()
            )
            if job is None or job.state != "failed":
                return False
            job.state, job.attempts, job.next_attempt_at = "queued", 0, datetime.now(UTC)
            job.error_code = None
            return True

    async def process(self, identity: uuid.UUID) -> bool:
        return bool(await self._process(identity))

    async def _process(self, identity: uuid.UUID) -> bool | None:
        """None signals a shared limit: stop the batch without touching other jobs."""
        opt = await self.options()
        # Dedicated connection retains the session advisory lock across commits.
        async with self.sessions.kw["bind"].connect() as conn, self.sessions(bind=conn) as s:
            key = advisory_key(identity)
            if not await s.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}):
                return False
            try:
                article = await s.scalar(
                    select(NewsArticle)
                    .where(NewsArticle.id == identity)
                    .with_for_update(read=True, key_share=True, skip_locked=True)
                )
                if article is None or article.status != ArticleStatus.new:
                    return False
                await s.execute(
                    insert(ArticleProcessing)
                    .values(article_id=identity)
                    .on_conflict_do_nothing(index_elements=["article_id"])
                )
                job = await s.scalar(
                    select(ArticleProcessing)
                    .where(ArticleProcessing.article_id == identity)
                    .with_for_update()
                )
                now = datetime.now(UTC)
                if job.state == "failed" and job.error_code in LOCAL_LIMITS:
                    # Restore only the last, provably unspent attempt.
                    job.attempts = max(0, job.attempts - 1)
                if (
                    job.state in {"success", "rejected"}
                    or job.attempts >= opt.max_attempts
                    or (job.state in {"queued", "failed"} and job.next_attempt_at > now)
                ):
                    return False
                job.state, job.attempts, job.lease_until = (
                    "running",
                    job.attempts + 1,
                    now + timedelta(minutes=10),
                )
                await s.commit()
                try:
                    raw = RawArticle(
                        title=article.title,
                        url=article.url,
                        description=article.description,
                        content=article.content,
                        published_at=article.published_at,
                        external_id=article.external_id,
                    )
                    data = await asyncio.to_thread(NewsNormalizer().normalize, raw)
                    ArticleSchema(source_id=article.source_id, **data)
                    original = data["content"] or data["description"] or ""
                    if not original:
                        raise ValueError("empty_article")
                    duplicate = await s.scalar(
                        select(NewsArticle.id)
                        .where(
                            NewsArticle.id != identity,
                            or_(
                                NewsArticle.canonical_url == data["canonical_url"],
                                NewsArticle.content_hash == data["content_hash"],
                                (NewsArticle.source_id == article.source_id)
                                & (NewsArticle.external_id == article.external_id)
                                if article.external_id
                                else False,
                            ),
                        )
                        .order_by(NewsArticle.collected_at, NewsArticle.id)
                        .limit(1)
                    )
                    if duplicate:
                        job.state, job.duplicate_of, article.status = (
                            "rejected",
                            duplicate,
                            ArticleStatus.rejected,
                        )
                        job.lease_until = None
                        await s.commit()
                        return False
                    categories = list(await s.scalars(select(Category).where(Category.is_active)))
                    catalog = {category.code: category.id for category in categories}
                    if not catalog:
                        raise AIError("category_catalog_empty")
                    await s.commit()
                    request = PublicNews(
                        title=data["title"], text=original[:100000], categories=list(catalog)
                    )
                    classification = await self.ai.generate(Task.classification, request)
                    codes = set(classification.categories)
                    if not codes or not codes <= catalog.keys():
                        raise AIError("invalid_categories")
                    clean_summary = short_excerpt(original, opt.summary_max_chars)
                    if clean_summary is None:
                        summary_request = request.model_copy(
                            update={
                                "topic": f"Выбери 2–4 предложения исходного текста на русском, без перефразирования и добавлений. Общий лимит {opt.summary_max_chars} символов."
                            }
                        )
                        summary = await self.ai.generate(Task.summary, summary_request)
                        clean_summary = validate_summary(
                            summary.summary, original, opt.summary_max_chars
                        )
                    # Serialize candidate inspection and grouping to avoid split event groups.
                    await s.execute(text("SELECT pg_advisory_lock(:k)"), {"k": GROUP_LOCK})
                    try:
                        group_id = await self._group(
                            s, article, data["title"], request, codes, catalog, opt
                        )
                        active = set(
                            await s.scalars(
                                select(Category.code).where(
                                    Category.is_active, Category.code.in_(codes)
                                )
                            )
                        )
                        if active != codes:
                            raise AIError("category_catalog_changed")
                        article.title, article.content, article.description = (
                            data["title"],
                            data["content"],
                            data["description"],
                        )
                        article.canonical_url, article.content_hash = (
                            data["canonical_url"],
                            data["content_hash"],
                        )
                        article.summary, article.group_id, article.status = (
                            clean_summary,
                            group_id,
                            ArticleStatus.processed,
                        )
                        await s.execute(
                            delete(NewsCategory).where(NewsCategory.article_id == identity)
                        )
                        for code in codes:
                            s.add(NewsCategory(article_id=identity, category_id=catalog[code]))
                        job.state, job.error_code, job.lease_until = "success", None, None
                        await s.commit()
                    finally:
                        await s.rollback()
                        await s.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": GROUP_LOCK})
                        await s.commit()
                    return True
                except Exception as exc:
                    await s.rollback()
                    job = await s.scalar(
                        select(ArticleProcessing).where(ArticleProcessing.article_id == identity)
                    )
                    if job is None:  # Retention cleanup ran during the provider request.
                        return False
                    if isinstance(exc, AIError) and exc.code in DEFERRED:
                        job.state, job.error_code, job.lease_until = "queued", exc.code, None
                        job.attempts -= 1
                        delay = exc.retry_after or 60
                        job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
                        await s.commit()
                        logger.info("AI batch paused reason=%s delay_s=%s", exc.code, delay)
                        return None
                    job.state = "rejected" if isinstance(exc, ValueError) else "failed"
                    job.error_code = (
                        exc.code
                        if isinstance(exc, AIError)
                        else "invalid_article"
                        if isinstance(exc, ValueError)
                        else "processing_error"
                    )
                    job.lease_until = None
                    job.next_attempt_at = datetime.now(UTC) + timedelta(
                        seconds=min(3600, 60 * 2 ** (job.attempts - 1))
                    )
                    if job.state == "rejected":
                        article = await s.get(NewsArticle, identity)
                        article.status = ArticleStatus.rejected
                    await s.commit()
                    logger.warning("Processing article=%s error=%s", identity, job.error_code)
                    return False
            finally:
                await s.rollback()
                await s.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                await s.commit()

    async def _group(
        self,
        s: AsyncSession,
        article: NewsArticle,
        title: str,
        request: PublicNews,
        codes: set[str],
        catalog: dict[str, uuid.UUID],
        opt: ProcessorOptions,
    ) -> uuid.UUID:
        instant = article.published_at or article.collected_at
        timestamp = func.coalesce(NewsArticle.published_at, NewsArticle.collected_at)
        tokens = sorted(words(title))[:12]
        candidates = []
        if tokens:
            candidates = list(
                await s.scalars(
                    select(NewsArticle)
                    .where(
                        NewsArticle.status == ArticleStatus.processed,
                        timestamp.between(
                            instant - timedelta(hours=opt.candidate_window_hours),
                            instant + timedelta(hours=opt.candidate_window_hours),
                        ),
                        NewsArticle.id.in_(
                            select(NewsCategory.article_id).where(
                                NewsCategory.category_id.in_([catalog[c] for c in codes])
                            )
                        ),
                        or_(*(NewsArticle.title.ilike("%" + token + "%") for token in tokens)),
                    )
                    .order_by(timestamp.desc(), NewsArticle.id)
                    .limit(opt.candidate_limit)
                )
            )
        for candidate in candidates:
            # Category overlap alone is insufficient; require substantive title overlap.
            overlap = words(title) & words(candidate.title)
            if len(overlap) < 2:
                continue
            comparison = request.model_copy(
                update={
                    "candidate_text": (
                        candidate.title + "\n" + (candidate.content or candidate.description or "")
                    )[:100000]
                }
            )
            await s.commit()
            result = await self.ai.generate(Task.duplicates, comparison)
            if result.duplicate:
                if candidate.group_id:
                    return candidate.group_id
                group = NewsGroup(event_key=str(candidate.id), title=candidate.title)
                s.add(group)
                await s.flush()
                candidate.group_id = group.id
                return group.id
        group = await s.scalar(select(NewsGroup).where(NewsGroup.event_key == str(article.id)))
        if group is not None:
            return group.id
        group = NewsGroup(event_key=str(article.id), title=title)
        s.add(group)
        await s.flush()
        return group.id
