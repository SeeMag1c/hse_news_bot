import asyncio
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field, HttpUrl, TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.client import AIClient
from app.ai.contracts import AIError, PublicNews, Task
from app.database.models import (
    AIProfile,
    ArticleStatus,
    Category,
    DeliveryHistory,
    DeliveryJob,
    NewsArticle,
    NewsCategory,
    NewsSource,
    SourceType,
    SystemSetting,
    User,
    UserCategory,
    UserSettings,
)

logger = logging.getLogger(__name__)
URL = TypeAdapter(HttpUrl)


class PersonalizationOptions(BaseModel):
    digest_limit: int = Field(default=10, ge=1, le=50)
    freshness_hours: int = Field(default=24, ge=1, le=720)
    candidate_limit: int = Field(default=20, ge=1, le=100)
    ai_enabled: bool = False
    rss_fallback: bool = False
    ai_timeout_seconds: float = Field(default=5, gt=0, le=30)
    cooldown_seconds: int = Field(default=10, ge=1, le=300)


@dataclass(frozen=True)
class NewsItem:
    id: uuid.UUID
    title: str
    summary: str
    categories: tuple[str, ...]
    published_at: datetime
    publication_date_missing: bool
    source: str
    url: str
    originals: tuple[tuple[str, str], ...]


def valid_url(value: str) -> bool:
    try:
        parsed = URL.validate_python(value)
        return (
            not parsed.username
            and not parsed.password
            and len(value) <= 2000
            and not any(character.isspace() or ord(character) < 32 for character in value)
        )
    except ValidationError:
        return False


class PersonalizationService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], ai: AIClient | None = None):
        self.sessions, self.ai = sessions, ai

    async def zone(self, telegram_id: int) -> str:
        async with self.sessions() as s:
            settings, _ = await self._context(s, telegram_id)
            return settings.timezone

    async def options(self) -> PersonalizationOptions:
        async with self.sessions() as s:
            settings = dict(
                (
                    await s.execute(
                        select(SystemSetting.key, SystemSetting.value).where(
                            SystemSetting.key.in_(
                                ["digest_limit", "freshness_hours", "personalization"]
                            )
                        )
                    )
                ).all()
            )
        values = dict(settings.get("personalization") or {})
        for key in ("digest_limit", "freshness_hours"):
            if key in settings:
                values[key] = settings[key]
        try:
            return PersonalizationOptions.model_validate(values)
        except (ValidationError, TypeError):
            raise ValueError("Настройки подборок временно недоступны.") from None

    async def _context(self, s: AsyncSession, telegram_id: int):
        row = (
            await s.execute(
                select(User, UserSettings)
                .join(UserSettings, UserSettings.user_id == User.id)
                .where(User.telegram_id == telegram_id)
            )
        ).first()
        if not row or not row[0].is_active:
            raise ValueError("Профиль недоступен. Выполните /start.")
        categories = list(
            await s.scalars(
                select(Category)
                .join(UserCategory, UserCategory.category_id == Category.id)
                .where(UserCategory.user_id == row[0].id, Category.is_active)
                .order_by(Category.code)
            )
        )
        return row[1], categories

    @staticmethod
    def _eligible(category_ids, now: datetime, opt: PersonalizationOptions):
        timestamp = func.coalesce(NewsArticle.published_at, NewsArticle.collected_at)
        ready = (
            (NewsArticle.status == ArticleStatus.processed)
            & (func.length(func.trim(NewsArticle.summary)) > 0)
            & NewsArticle.id.in_(
                select(NewsCategory.article_id).where(NewsCategory.category_id.in_(category_ids))
            )
        )
        if opt.rss_fallback:
            # Keep raw articles in the AI queue and leave moderation decisions intact.
            ready |= (
                (NewsSource.type == SourceType.rss)
                & (NewsArticle.status == ArticleStatus.new)
                & (func.length(func.trim(NewsArticle.description)) > 0)
                & NewsArticle.category.in_(select(Category.code).where(Category.id.in_(category_ids)))
                & ~select(AIProfile.task).where(AIProfile.task.in_(["classification", "summary"])).exists()
            )
        return (
            select(
                NewsArticle.id,
                func.coalesce(NewsArticle.group_id, NewsArticle.id).label("event_id"),
                timestamp.label("effective_at"),
                func.row_number()
                .over(
                    partition_by=func.coalesce(NewsArticle.group_id, NewsArticle.id),
                    order_by=(timestamp.desc(), NewsArticle.id.desc()),
                )
                .label("event_rank"),
            )
            .join(NewsSource, NewsSource.id == NewsArticle.source_id)
            .where(
                NewsSource.is_active,
                ~NewsArticle.is_excluded,
                ready,
                func.length(func.trim(NewsArticle.title)) > 0,
                NewsArticle.url.op("~")(r"^https?://[^/@\s]+([/?#]|$)"),
                timestamp >= now - timedelta(hours=opt.freshness_hours),
                timestamp <= now,
            )
        )

    async def build(self, telegram_id: int, category_id: uuid.UUID | None = None) -> list[NewsItem]:
        opt, now = await self.options(), datetime.now(UTC)
        async with self.sessions.begin() as s:
            settings, categories = await self._context(s, telegram_id)
            settings = await s.scalar(
                select(UserSettings).where(UserSettings.id == settings.id).with_for_update()
            )
            if settings.last_news_request_at and now - settings.last_news_request_at < timedelta(
                seconds=opt.cooldown_seconds
            ):
                raise ValueError("Слишком частые запросы. Подождите несколько секунд.")
            settings.last_news_request_at = now
            ids = [category.id for category in categories]
            if category_id is not None:
                if category_id not in ids:
                    raise ValueError("Категория недоступна. Выберите её в разделе «Мои категории».")
                ids = [category_id]
            if not ids:
                return []
            eligible = self._eligible(ids, now, opt).subquery()
            selected = list(
                await s.scalars(
                    select(eligible.c.id)
                    .where(eligible.c.event_rank == 1)
                    .order_by(eligible.c.effective_at.desc(), eligible.c.id.desc())
                    .limit(max(opt.digest_limit, opt.candidate_limit))
                )
            )
        items = await self.current(telegram_id, selected, category_id=category_id)
        if opt.ai_enabled and self.ai and items:
            scores = {}
            try:
                async with asyncio.timeout(opt.ai_timeout_seconds):
                    for item in items:
                        response = await self.ai.generate(
                            Task.relevance,
                            PublicNews(
                                title=item.title[:1000],
                                text=item.summary[:100000],
                                categories=[c.code for c in categories],
                                topic=", ".join(c.code for c in categories),
                            ),
                        )
                        score = float(response.score)
                        if not math.isfinite(score) or not 0 <= score <= 1:
                            raise AIError("invalid_relevance")
                        scores[item.id] = score
                # Recency remains primary at hour granularity; relevance orders a cohort.
                items.sort(
                    key=lambda item: (
                        int(item.published_at.timestamp() // 3600),
                        scores[item.id],
                        item.published_at,
                        item.id,
                    ),
                    reverse=True,
                )
            except Exception:
                logger.info("AI ranking unavailable; using chronological order")
        return items[: opt.digest_limit]

    async def scheduled(self, telegram_id: int, user_id: uuid.UUID) -> list[NewsItem]:
        options = await self.options()
        async with self.sessions() as session:
            _, categories = await self._context(session, telegram_id)
            eligible = self._eligible(
                [category.id for category in categories], datetime.now(UTC), options
            ).subquery()
            sent = (
                select(
                    DeliveryHistory.publication_id,
                    DeliveryHistory.event_id,
                    NewsArticle.group_id.label("current_group"),
                )
                .join(DeliveryJob, DeliveryJob.id == DeliveryHistory.job_id)
                .outerjoin(NewsArticle, NewsArticle.id == DeliveryHistory.article_id)
                .where(DeliveryJob.user_id == user_id, DeliveryHistory.status == "sent")
                .subquery()
            )
            duplicate = (
                select(1)
                .select_from(sent)
                .where(
                    (sent.c.publication_id == eligible.c.id)
                    | (sent.c.event_id == eligible.c.event_id)
                    | (sent.c.current_group == eligible.c.event_id)
                )
                .exists()
            )
            identities = list(
                await session.scalars(
                    select(eligible.c.id)
                    .where(eligible.c.event_rank == 1, ~duplicate)
                    .order_by(eligible.c.effective_at.desc(), eligible.c.id.desc())
                    .limit(options.digest_limit)
                )
            )
        return await self.current(telegram_id, identities, representative=False)

    async def current(
        self,
        telegram_id: int,
        identities: list[uuid.UUID],
        *,
        category_id: uuid.UUID | None = None,
        representative: bool = True,
    ) -> list[NewsItem]:
        opt, now = await self.options(), datetime.now(UTC)
        async with self.sessions() as s:
            _, categories = await self._context(s, telegram_id)
            ids = [c.id for c in categories]
            if category_id:
                ids = [category_id] if category_id in ids else []
            if not ids or not identities:
                return []
            # Recheck the entire eligible set before pagination, not a stale FSM snapshot.
            eligible = self._eligible(ids, now, opt).subquery()
            accepted = select(eligible.c.id)
            if representative:
                accepted = accepted.where(eligible.c.event_rank == 1)
            rows = list(
                (
                    await s.execute(
                        select(NewsArticle, NewsSource.name)
                        .join(NewsSource)
                        .where(NewsArticle.id.in_(identities[:100]), NewsArticle.id.in_(accepted))
                    )
                ).all()
            )
            groups = {a.group_id for a, _ in rows if a.group_id}
            rss_labels = {c.code: c.name for c in categories}
            labels = {}
            for identity, name in (
                await s.execute(
                    select(NewsCategory.article_id, Category.name)
                    .join(Category)
                    .where(NewsCategory.article_id.in_([a.id for a, _ in rows]), Category.is_active)
                    .order_by(Category.name)
                )
            ).all():
                labels.setdefault(identity, []).append(name)
            originals = {}
            timestamp = func.coalesce(NewsArticle.published_at, NewsArticle.collected_at)
            for group, url, name in (
                await s.execute(
                    select(NewsArticle.group_id, NewsArticle.url, NewsSource.name)
                    .join(NewsSource)
                    .where(
                        NewsArticle.group_id.in_(groups),
                        NewsSource.is_active,
                        ~NewsArticle.is_excluded,
                        NewsArticle.status == ArticleStatus.processed,
                        timestamp.between(now - timedelta(hours=opt.freshness_hours), now),
                    )
                    .order_by(NewsArticle.collected_at, NewsArticle.id)
                )
            ).all():
                if valid_url(url):
                    originals.setdefault(group, []).append((name, url))
            mapped = {
                a.id: NewsItem(
                    a.id,
                    a.title,
                    a.description.strip()[:600] if a.status == ArticleStatus.new else a.summary,
                    (rss_labels[a.category],) if a.status == ArticleStatus.new else tuple(labels.get(a.id, [])),
                    a.published_at or a.collected_at,
                    a.published_at is None,
                    name,
                    a.url,
                    tuple(dict.fromkeys(originals.get(a.group_id, []))),
                )
                for a, name in rows
                if valid_url(a.url)
            }
            return [mapped[identity] for identity in identities if identity in mapped]
