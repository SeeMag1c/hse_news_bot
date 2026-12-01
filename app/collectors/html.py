import asyncio
import time
import urllib.robotparser
from urllib.parse import urljoin, urlsplit

import trafilatura
from bs4 import BeautifulSoup

from app.collectors.base import BaseCollector, FetchResult
from app.schemas.articles import RawArticle

_host_locks: dict[str, asyncio.Lock] = {}
_host_last_request: dict[str, float] = {}


class HTMLCollector(BaseCollector):
    async def fetch(self) -> FetchResult:
        await self._respect_robots_and_delay(self.source.url)
        return await super().fetch()

    async def _respect_robots_and_delay(self, url: str) -> None:
        parsed = urlsplit(url)
        host = parsed.netloc
        lock = _host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            robots_url = f"{parsed.scheme}://{host}/robots.txt"
            try:
                result = await self.http.get(robots_url, headers={"User-Agent": self.config.user_agent})
                parser = urllib.robotparser.RobotFileParser()
                parser.set_url(robots_url)
                parser.parse(result.text.splitlines())
                if not parser.can_fetch(self.config.user_agent, url):
                    raise PermissionError("robots.txt forbids collection")
                delay = parser.crawl_delay(self.config.user_agent) or parser.crawl_delay("*") or 0
            except PermissionError:
                raise
            except Exception:  # robots unavailable: continue conservatively
                delay = 1
            delay = max(float(delay), float(self.source.settings.get("request_delay_seconds", 0)))
            wait = delay - (time.monotonic() - _host_last_request.get(host, 0))
            if wait > 0:
                await asyncio.sleep(wait)
            _host_last_request[host] = time.monotonic()

    async def parse(self, result: FetchResult) -> list[RawArticle]:
        settings = self.source.settings
        soup = BeautifulSoup(result.content, "html.parser")
        item_selector = settings.get("item_selector")
        link_selector = settings.get("link_selector", "a")
        containers = soup.select(item_selector) if item_selector else soup.select(link_selector)
        articles = []
        for container in containers:
            link = container.select_one(link_selector) if item_selector else container
            if not link or not link.get("href"):
                continue
            title_node = container.select_one(settings.get("title_selector", "")) if settings.get("title_selector") else link
            title = title_node.get_text(" ", strip=True) if title_node else ""
            if not title:
                continue
            def text(selector: str, current=container) -> str | None:
                node = current.select_one(selector) if selector else None
                return node.get_text(" ", strip=True) if node else None
            image = container.select_one(settings.get("image_selector", "")) if settings.get("image_selector") else None
            articles.append(RawArticle(
                title=title, url=urljoin(result.url, link["href"]),
                description=text(settings.get("description_selector", "")),
                author=text(settings.get("author_selector", "")),
                published_at=text(settings.get("date_selector", "")),
                image_url=urljoin(result.url, image.get("src")) if image and image.get("src") else None,
            ))
        if settings.get("extract_full_text"):
            await asyncio.gather(*(self._fill_content(article) for article in articles))
        return articles

    async def _fill_content(self, article: RawArticle) -> None:
        await self._respect_robots_and_delay(article.url)
        async with self.semaphore:
            response = await self.http.get(article.url, headers={"User-Agent": self.config.user_agent})
        response.raise_for_status()
        article.content = trafilatura.extract(
            response.text, include_comments=False, include_tables=False
        )

