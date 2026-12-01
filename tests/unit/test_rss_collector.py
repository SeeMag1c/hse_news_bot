import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.collectors.base import FetchResult
from app.collectors.rss import RSSCollector
from app.config import Settings
from app.database.models import NewsSource, SourceType

FIXTURES = Path(__file__).parents[1] / "fixtures"


@pytest.mark.parametrize("filename,count", [("news.rss", 2), ("news.atom", 1)])
async def test_local_feeds(filename, count):
    async with httpx.AsyncClient() as client:
        source = NewsSource(url="https://example.com/feed", settings={}, type=SourceType.rss)
        collector = RSSCollector(source, client, Settings(), asyncio.Semaphore(2))
        items = await collector.parse(FetchResult((FIXTURES / filename).read_bytes(), httpx.Headers(), 200, source.url))
        assert len(items) == count
        assert items[0].published_at.hour == 9
        assert items[0].author
        if filename.endswith("rss"):
            assert items[0].content == "<p>Полный текст</p>"
            assert items[0].image_url.endswith("image.jpg")
            assert items[1].url == "https://example.com/b"
            assert items[1].published_at is None


@pytest.mark.parametrize("body", [b"<rss><channel><item>", b"not xml", b"<html></html>"])
async def test_malformed_xml(body):
    async with httpx.AsyncClient() as client:
        collector = RSSCollector(NewsSource(settings={}), client, Settings(), asyncio.Semaphore(1))
        with pytest.raises(ValueError):
            await collector.parse(FetchResult(body, httpx.Headers(), 200, "https://example.com"))


async def test_robots_denial_prevents_feed_request():
    paths = []
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /feed")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = NewsSource(url="https://example.com/feed", settings={})
        collector = RSSCollector(source, client, Settings(), asyncio.Semaphore(1))
        with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")):
            with pytest.raises(PermissionError):
                await collector.collect()
    assert paths == ["/robots.txt"]


async def test_timeouts_are_retried_with_limit():
    calls = 0
    async def handler(request):
        nonlocal calls
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls += 1
        raise httpx.ReadTimeout("unavailable", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = NewsSource(url="https://example.com/feed", settings={"request_delay_seconds": 0})
        collector = RSSCollector(source, client, Settings(http_retries=1), asyncio.Semaphore(1))
        with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")), patch("app.collectors.base.asyncio.sleep", AsyncMock()):
            with pytest.raises(httpx.ReadTimeout):
                await collector.collect()
    assert calls == 2
