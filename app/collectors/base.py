import abc
import asyncio
import email.utils
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import Settings
from app.database.models import NewsSource
from app.schemas.articles import RawArticle
from app.utils.security import SafeHttpClient


@dataclass
class FetchResult:
    content: bytes
    headers: httpx.Headers
    status_code: int
    url: str


class NotModified(Exception):
    pass


class BaseCollector(abc.ABC):
    def __init__(
        self, source: NewsSource, client: httpx.AsyncClient, config: Settings,
        semaphore: asyncio.Semaphore,
    ):
        self.source = source
        self.config = config
        self.semaphore = semaphore
        self.http = SafeHttpClient(
            client, max_redirects=config.http_max_redirects,
            max_bytes=config.http_max_response_bytes,
        )

    async def fetch(self) -> FetchResult:
        headers = {"User-Agent": self.config.user_agent}
        if self.source.etag:
            headers["If-None-Match"] = self.source.etag
        if self.source.last_modified:
            headers["If-Modified-Since"] = self.source.last_modified
        extra_headers = self.source.settings.get("headers", {})
        headers.update(extra_headers)
        last_error: Exception | None = None
        for attempt in range(self.config.http_retries + 1):
            try:
                async with self.semaphore, asyncio.timeout(self.config.http_timeout_seconds):
                    response = await self.http.get(
                        self.source.url, headers=headers, params=self.request_params()
                    )
                if response.status_code == 304:
                    raise NotModified
                if response.status_code == 429:
                    if attempt >= self.config.http_retries:
                        response.raise_for_status()
                    await asyncio.sleep(self.retry_delay(response, attempt))
                    continue
                response.raise_for_status()
                return FetchResult(
                    response.content, response.headers, response.status_code, str(response.url)
                )
            except NotModified:
                raise
            except (TimeoutError, httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
                last_error = exc
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                    raise
                if attempt >= self.config.http_retries:
                    raise
                await asyncio.sleep(min(30.0, 0.5 * (2**attempt) + random.uniform(0, 0.5)))
        raise RuntimeError("fetch retry loop exhausted") from last_error

    def request_params(self) -> dict[str, Any]:
        return {}

    @staticmethod
    def retry_delay(response: httpx.Response, attempt: int) -> float:
        value = response.headers.get("retry-after")
        if value:
            try:
                return min(float(value), 300)
            except ValueError:
                try:
                    target = email.utils.parsedate_to_datetime(value)
                    return max(0, min((target - datetime.now(UTC)).total_seconds(), 300))
                except (TypeError, ValueError):
                    pass
        return min(30.0, 0.5 * (2**attempt) + random.uniform(0, 0.5))

    @abc.abstractmethod
    async def parse(self, result: FetchResult) -> list[RawArticle]: ...

    async def collect(self) -> tuple[list[RawArticle], FetchResult]:
        result = await self.fetch()
        return await self.parse(result), result

