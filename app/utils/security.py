import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx


class UnsafeURLError(ValueError):
    pass


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return bool(ip.is_global) and not any(
        (ip.is_private, ip.is_loopback, ip.is_link_local, ip.is_multicast,
         ip.is_reserved, ip.is_unspecified)
    )


async def validate_public_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UnsafeURLError("Only public HTTP(S) URLs are allowed")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URL credentials are forbidden")
    try:
        literal = ipaddress.ip_address(parsed.hostname)
        addresses = {str(literal)}
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(
                parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise UnsafeURLError("Host cannot be resolved") from exc
        addresses = {info[4][0] for info in infos}
    if not addresses or not all(is_public_ip(address) for address in addresses):
        raise UnsafeURLError("Private, local, link-local and reserved addresses are forbidden")
    return sorted(addresses)[0]


class SafeHttpClient:
    def __init__(self, client: httpx.AsyncClient, *, max_redirects: int, max_bytes: int):
        self.client = client
        self.max_redirects = max_redirects
        self.max_bytes = max_bytes
        self.before_request: Callable[[str], Awaitable[None]] | None = None

    async def get(self, url: str, **kwargs) -> httpx.Response:
        current = url
        kwargs = dict(kwargs)
        headers = httpx.Headers(kwargs.pop("headers", {}))
        for _ in range(self.max_redirects + 1):
            address = await validate_public_url(current)
            if self.before_request:
                await self.before_request(current)
            target = httpx.URL(current)
            request_headers = headers.copy()
            request_headers["Host"] = target.netloc.decode("ascii")
            request_headers["Cookie"] = headers.get("Cookie", "")
            # A pinned IP must not share a TLS connection/cookie jar across hostnames.
            request_headers["Connection"] = "close"
            # Connect to the checked address, preserving TLS SNI and certificate validation.
            pinned = target.copy_with(host=address) if address else target
            async with self.client.stream("GET", pinned, headers=request_headers,
                                          extensions={"sni_hostname": target.host},
                                          follow_redirects=False, **kwargs) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        response.raise_for_status()
                    destination = urljoin(current, location)
                    if httpx.URL(destination).scheme != target.scheme or httpx.URL(destination).netloc != target.netloc:
                        for key in list(headers):
                            if key.lower() not in {"user-agent", "accept"}:
                                del headers[key]
                    if target.scheme == "https" and httpx.URL(destination).scheme != "https":
                        raise UnsafeURLError("HTTPS downgrade is forbidden")
                    current = destination
                    kwargs.pop("params", None)
                    continue
                length = response.headers.get("content-length")
                if length and int(length) > self.max_bytes:
                    raise httpx.HTTPError("Response exceeds configured size limit")
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise httpx.HTTPError("Response exceeds configured size limit")
                    chunks.append(chunk)
                response._content = b"".join(chunks)  # noqa: SLF001
                response.request = httpx.Request("GET", current)
                return response
        raise httpx.TooManyRedirects("Too many redirects", request=httpx.Request("GET", url))

