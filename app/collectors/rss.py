import asyncio
import calendar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

import feedparser

from app.collectors.base import BaseCollector, FetchResult
from app.schemas.articles import RawArticle


def entry_date(entry: dict[str, Any]) -> datetime | None:
    value = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(value), UTC) if value else None


class RSSCollector(BaseCollector):
    async def fetch(self) -> FetchResult:
        from app.collectors.robots import RobotsPolicy
        policy = RobotsPolicy(self.http.client, self.config, self.source.settings)
        self.http.before_request = policy.check
        return await super().fetch()

    async def parse(self, result: FetchResult) -> list[RawArticle]:
        # feedparser is synchronous but CPU-only and bounded by the response size limit.
        feed = await asyncio.to_thread(feedparser.parse, result.content)
        if feed.bozo or not feed.version:
            raise ValueError("Invalid RSS/Atom feed")
        articles = []
        for entry in feed.entries:
            link = entry.get("link")
            title = entry.get("title")
            if not link or not title:
                continue
            image = None
            media = entry.get("media_content") or entry.get("media_thumbnail") or []
            if media:
                image = media[0].get("url")
            if not image:
                image = next((item.get("href") for item in entry.get("enclosures", [])
                              if item.get("type", "").startswith("image/")), None)
            articles.append(RawArticle(
                external_id=entry.get("id") or entry.get("guid"), title=title, url=urljoin(result.url, link),
                description=entry.get("summary"), content=(entry.get("content") or [{}])[0].get("value"),
                author=entry.get("author"), published_at=entry_date(entry),
                language=entry.get("language"), image_url=urljoin(result.url, image) if image else None,
            ))
        return articles

