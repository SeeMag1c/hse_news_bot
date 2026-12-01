import asyncio
import uuid

import httpx
import pytest

from app.collectors.api import APICollector
from app.collectors.base import FetchResult
from app.collectors.html import HTMLCollector
from app.collectors.rss import RSSCollector
from app.config import Settings
from app.database.models import NewsSource, SourceType


def collector(cls, source_type, settings=None):
    source = NewsSource(id=uuid.uuid4(), name="test", url="https://example.com/feed",
                        type=source_type, settings=settings or {}, check_interval_minutes=10)
    return cls(source, httpx.AsyncClient(), Settings(), asyncio.Semaphore(2))


@pytest.mark.asyncio
async def test_rss_and_atom_parsing():
    rss = b'<rss version="2.0"><channel><item><title>RSS title</title><link>https://example.com/1</link><guid>1</guid></item></channel></rss>'
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom title</title><link href="https://example.com/2"/><id>2</id></entry></feed>'
    for body, expected in ((rss, "RSS title"), (atom, "Atom title")):
        instance = collector(RSSCollector, SourceType.rss)
        try:
            items = await instance.parse(FetchResult(body, httpx.Headers(), 200, "https://example.com"))
            assert items[0].title == expected
        finally:
            await instance.http.client.aclose()


@pytest.mark.asyncio
async def test_api_mapping():
    instance = collector(APICollector, SourceType.api, {
        "items_path": "data.items", "field_mapping": {"title": "headline", "url": "link", "author": "by"}
    })
    try:
        result = FetchResult(b'{"data":{"items":[{"headline":"A","link":"https://example.com/a"}]}}', httpx.Headers(), 200, "https://example.com")
        items = await instance.parse(result)
        assert items[0].title == "A"
        assert items[0].author is None
    finally:
        await instance.http.client.aclose()


@pytest.mark.asyncio
async def test_html_mapping():
    instance = collector(HTMLCollector, SourceType.html, {
        "item_selector": "article", "link_selector": "a", "title_selector": "h2",
        "description_selector": ".summary",
    })
    try:
        body = b'<article><h2>Hello</h2><a href="/a">read</a><div class="summary">Summary</div></article>'
        items = await instance.parse(FetchResult(body, httpx.Headers(), 200, "https://example.com/news"))
        assert items[0].url == "https://example.com/a"
        assert items[0].description == "Summary"
    finally:
        await instance.http.client.aclose()

