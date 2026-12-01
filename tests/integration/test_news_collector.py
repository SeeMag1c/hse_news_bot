import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.database.models import CollectionLog, LogStatus, NewsArticle, NewsSource, SourceType
from app.services.collector_service import CollectorService

pytestmark = pytest.mark.integration
BODY = (Path(__file__).parents[1] / "fixtures" / "news.rss").read_bytes()


async def test_storage_duplicates_conditionals_and_parallelism(pg_sessions):
    active = maximum = 0
    conditional = False
    overlap = asyncio.Event()
    async def handler(request):
        nonlocal active, maximum, conditional
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        active += 1
        maximum = max(maximum, active)
        if active == 2:
            overlap.set()
        await asyncio.wait_for(overlap.wait(), timeout=5)
        active -= 1
        if conditional:
            assert request.headers["if-none-match"] == '"v1"'
            assert request.headers["if-modified-since"] == "Tue, 01 Dec 2026 09:00:00 GMT"
            return httpx.Response(304)
        return httpx.Response(200, content=BODY, headers={"ETag": '"v1"', "Last-Modified": "Tue, 01 Dec 2026 09:00:00 GMT"})

    async with pg_sessions.begin() as s:
        sources = [NewsSource(name=str(i), url=f"https://example.com/feed{i}", type=SourceType.rss, settings={"request_delay_seconds": 0}) for i in range(3)]
        s.add_all(sources)
        s.add(NewsSource(name="disabled", url="https://example.com/disabled", type=SourceType.rss, is_active=False))
    service = CollectorService(pg_sessions, Settings(http_max_connections=2), client_factory=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")):
        assert all((await service.collect_all()).values())
        assert 1 < maximum <= 2
        assert await service.collect_source(sources[0].id)
        conditional = True
        assert await service.collect_source(sources[0].id)
        # Concurrent attempts for one source cannot create duplicate publications.
        await asyncio.gather(service.collect_source(sources[0].id), service.collect_source(sources[0].id))
    async with pg_sessions() as s:
        assert await s.scalar(select(func.count()).select_from(NewsArticle)) == 2
        assert await s.scalar(select(func.sum(CollectionLog.duplicate_count))) >= 2
        assert not await s.scalar(select(func.count()).select_from(CollectionLog).where(CollectionLog.status == LogStatus.failed))
        article = await s.scalar(select(NewsArticle).where(NewsArticle.external_id == "article-1"))
        assert article.content == "Полный текст"
        assert article.published_at.hour == 9
        assert article.canonical_url == "https://example.com/a"


@pytest.mark.parametrize("mode", ["unavailable", "broken", "private"])
async def test_failure_is_recorded(pg_sessions, mode):
    async def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(503) if mode == "unavailable" else httpx.Response(200, content=b"<broken>")
    async with pg_sessions.begin() as s:
        source = NewsSource(name="test", url="http://127.0.0.1/feed" if mode == "private" else "https://example.com/feed", type=SourceType.rss, settings={"request_delay_seconds": 0})
        s.add(source)
    service = CollectorService(pg_sessions, Settings(http_retries=0), client_factory=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    if mode == "private":
        assert not await service.collect_source(source.id)
    else:
        with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")):
            assert not await service.collect_source(source.id)
    async with pg_sessions() as s:
        log = await s.scalar(select(CollectionLog))
        assert log.status == LogStatus.failed
        assert log.finished_at and log.error_count == 1
        assert "http" not in log.error_message
        assert await s.scalar(select(func.count()).select_from(NewsArticle)) == 0
