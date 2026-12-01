"""Per-origin robots and request pacing for RSS, including redirect destinations."""
import asyncio
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.config import Settings
from app.utils.security import SafeHttpClient

_locks: dict[str, asyncio.Lock] = {}
_last: dict[str, float] = {}


class RobotsPolicy:
    def __init__(self, client: httpx.AsyncClient, config: Settings, settings: dict):
        self.http = SafeHttpClient(client, max_redirects=config.http_max_redirects,
                                   max_bytes=min(config.http_max_response_bytes, 512_000))
        self.agent = config.user_agent
        self.delay = max(0, float(settings.get("request_delay_seconds", 1)))
        self.parsers: dict[str, RobotFileParser] = {}

    async def check(self, url: str) -> None:
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with _locks.setdefault(origin, asyncio.Lock()):
            parser = self.parsers.get(origin)
            if parser is None:
                response = await self.http.get(origin + "/robots.txt", headers={"User-Agent": self.agent})
                if response.status_code in {401, 403}:
                    raise PermissionError("robots.txt forbids collection")
                if response.status_code not in {404, 410}:
                    response.raise_for_status()
                parser = RobotFileParser()
                parser.parse([] if response.status_code in {404, 410} else response.text.splitlines())
                self.parsers[origin] = parser
            if not parser.can_fetch(self.agent, url):
                raise PermissionError("robots.txt forbids collection")
            rate = parser.request_rate(self.agent)
            delay = max(self.delay, parser.crawl_delay(self.agent) or 0,
                        rate.seconds / rate.requests if rate else 0)
            await asyncio.sleep(max(0, delay - (time.monotonic() - _last.get(origin, 0))))
            _last[origin] = time.monotonic()
