import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select, text

from app.database.models import ArticleStatus, NewsArticle, NewsSource, SourceType
from app.database.session import get_session
from app.main import app
from app.services.collector_service import advisory_key
from app.services.deduplicator import NewsDeduplicator

pytestmark = pytest.mark.integration


async def source(session):
    item = NewsSource(
        name="Integration", url="https://example.com/feed", type=SourceType.rss,
        settings={}, check_interval_minutes=10,
    )
    session.add(item)
    await session.commit()
    return item


def article_values(source_id, article_id=None):
    return {
        "id": article_id or uuid.uuid4(), "source_id": source_id, "external_id": "same-id",
        "title": "Article", "url": "https://example.com/a?utm_source=x",
        "canonical_url": "https://example.com/a", "content_hash": "a" * 64,
        "collected_at": datetime.now(UTC), "language": "en", "category": "technology",
        "status": ArticleStatus.new,
    }


@pytest.mark.asyncio
async def test_atomic_deduplication_and_persistence(pg_sessions):
    async with pg_sessions() as session:
        item = await source(session)
        deduplicator = NewsDeduplicator()
        assert await deduplicator.insert(session, article_values(item.id))
        assert not await deduplicator.insert(session, article_values(item.id))
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(NewsArticle)) == 1


@pytest.mark.asyncio
async def test_postgres_advisory_lock_excludes_second_session(pg_sessions):
    source_id = uuid.uuid4()
    key = advisory_key(source_id)
    async with pg_sessions() as first, pg_sessions() as second:
        assert (await first.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})).scalar()
        assert not (await second.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})).scalar()
        await first.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})


@pytest.mark.asyncio
async def test_api_filters_pagination_and_admin_auth(pg_sessions):
    async with pg_sessions() as session:
        item = await source(session)
        session.add(NewsArticle(**article_values(item.id)))
        await session.commit()

    async def session_override():
        async with pg_sessions() as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/articles", params={"category": "technology", "limit": 1})
        assert response.status_code == 200
        assert response.json()["total"] == 1
        unauthorized = await client.post("/api/v1/sources", json={
            "name": "x", "url": "https://example.com/x", "type": "rss"
        })
        assert unauthorized.status_code == 401
    app.dependency_overrides.pop(get_session, None)

