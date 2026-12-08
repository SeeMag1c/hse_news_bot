import uuid
from datetime import UTC, datetime, time

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.database import models as m
from app.database.initialize import CATEGORIES, initialize
from app.database.repositories.storage import DeliveryJobRepository, Repositories

pytestmark = pytest.mark.integration


async def test_initialize_and_registration(pg_sessions):
    async with pg_sessions.begin() as s:
        await initialize(s)
        await initialize(s)
        r = Repositories(s)
        user = await r.users.register(123456789012)
        assert (await r.users.register(user.telegram_id)).id == user.id
        categories = await r.tables["categories"].list()
        assert len(categories) == len(CATEGORIES)
        await r.users.set_categories(user.id, [categories[0].id] * 2)
        assert await s.scalar(select(func.count()).select_from(m.UserCategory)) == 1
        await r.tables["user_schedules"].add(user_id=user.id, local_time=time(9))
        await r.tables["user_schedules"].add(user_id=user.id, local_time=time(18))
        await r.settings.set("digest_limit", 5)
        await initialize(s)
        assert (
            await s.scalar(
                select(m.SystemSetting.value).where(m.SystemSetting.key == "digest_limit")
            )
            == 5
        )
        assert user.created_at.utcoffset().total_seconds() == 0


async def test_unique_and_secret_constraints(pg_sessions):
    async with pg_sessions.begin() as s:
        s.add(m.User(telegram_id=7))
        await s.flush()
        with pytest.raises(IntegrityError):
            async with s.begin_nested():
                s.add(m.User(telegram_id=7))
                await s.flush()
        with pytest.raises(IntegrityError):
            async with s.begin_nested():
                s.add(
                    m.AIConfiguration(
                        name="bad",
                        base_url="https://example.invalid",
                        model="test",
                        secret_ref="plaintext",  # noqa: S106
                    )
                )
                await s.flush()


async def test_claim_and_fenced_completion(pg_sessions):
    now = datetime.now(UTC)
    async with pg_sessions.begin() as s:
        r = Repositories(s)
        user = await r.users.register(42)
        await r.delivery_jobs.add(user_id=user.id, scheduled_at=now, next_attempt_at=now)
    async with pg_sessions() as first, pg_sessions() as second:
        jobs = await DeliveryJobRepository(first).claim(now)
        assert len(jobs) == 1
        assert await DeliveryJobRepository(second).claim(now) == []
        await second.rollback()
        await first.commit()
        job = jobs[0]
        assert not await DeliveryJobRepository(first).finish(
            job.id, uuid.uuid4(), now, success=True
        )
        assert await DeliveryJobRepository(first).finish(job.id, job.lease_token, now, success=True)
        assert job.attempts == 1
        await first.commit()


async def test_grouping_history_and_foreign_keys(pg_sessions):
    async with pg_sessions.begin() as s:
        r = Repositories(s)
        user = await r.users.register(99)
        source = await r.tables["news_sources"].add(
            name="Test", url="https://example.invalid/rss", type=m.SourceType.rss
        )
        group = await r.tables["news_groups"].add(event_key="event", title="Event")
        article = await r.tables["news_articles"].add(
            source_id=source.id,
            group_id=group.id,
            title="Test",
            url="https://example.invalid/a",
            canonical_url="https://example.invalid/a",
            content_hash="b" * 64,
        )
        category = await r.tables["categories"].add(code="test", name="Test")
        await r.tables["news_categories"].add(article_id=article.id, category_id=category.id)
        job = await r.delivery_jobs.add(user_id=user.id, scheduled_at=datetime.now(UTC))
        history = await r.tables["delivery_history"].add(
            job_id=job.id,
            article_id=article.id,
            publication_id=article.id,
            status="sent",
            delivered_at=datetime.now(UTC),
        )
        with pytest.raises(IntegrityError):
            async with s.begin_nested():
                await r.tables["delivery_history"].add(
                    job_id=job.id, article_id=article.id, publication_id=article.id
                )
        await r.tables["news_articles"].remove(article.id)
        await s.refresh(history)
        assert history.article_id is None
        assert history.status == "sent"
        assert await s.scalar(select(func.count()).select_from(m.NewsCategory)) == 0
        assert await r.tables["news_groups"].change(group.id, title="Changed") is group
        assert group.title == "Changed"
