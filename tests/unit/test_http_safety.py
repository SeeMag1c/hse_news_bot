from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.utils.security import SafeHttpClient, UnsafeURLError


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://10.0.0.1/", "http://[::1]/", "http://user:pass@example.com/"])
async def test_unsafe_targets_never_reach_transport(url):
    calls = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request))) as client:
        safe = SafeHttpClient(client, max_redirects=2, max_bytes=1024)
        with pytest.raises(UnsafeURLError):
            await safe.get(url)
    assert not calls


async def test_pinned_address_and_cross_origin_header_stripping():
    calls = []
    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(302, headers={"Location": "https://other.example/feed"})
        return httpx.Response(304)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        safe = SafeHttpClient(client, max_redirects=2, max_bytes=1024)
        with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")):
            response = await safe.get("https://example.com/feed", headers={"Authorization": "Bearer test", "If-None-Match": "v1"})
    assert calls[0].url.host == "93.184.216.34"
    assert calls[0].headers["host"] == "example.com"
    assert calls[0].extensions["sni_hostname"] == "example.com"
    assert "authorization" not in calls[1].headers
    assert "if-none-match" not in calls[1].headers
    assert str(response.url) == "https://other.example/feed"
    assert response.status_code == 304


@pytest.mark.asyncio
async def test_redirect_target_is_revalidated():
    def handler(request: httpx.Request):
        if request.url.path == "/start":
                return httpx.Response(302, headers={"Location": "https://127.0.0.1/private"})
        return httpx.Response(200, content=b"should not be reached")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        safe = SafeHttpClient(client, max_redirects=3, max_bytes=1024)
        validator = AsyncMock(side_effect=["93.184.216.34", UnsafeURLError("private")])
        with patch("app.utils.security.validate_public_url", new=validator) as validate:
            with pytest.raises(UnsafeURLError):
                await safe.get("https://example.com/start")
        assert validate.await_count == 2
        assert validate.await_args_list[1].args[0] == "https://127.0.0.1/private"


@pytest.mark.asyncio
async def test_response_size_is_limited():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"12345"))
    ) as client:
        safe = SafeHttpClient(client, max_redirects=1, max_bytes=4)
        with patch("app.utils.security.validate_public_url", new=AsyncMock(return_value="93.184.216.34")):
            with pytest.raises(httpx.HTTPError, match="size limit"):
                await safe.get("https://example.com/large")

