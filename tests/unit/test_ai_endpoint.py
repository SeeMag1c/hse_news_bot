from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.ai.client import AIClient
from app.ai.contracts import AIError, Options, PublicNews, Task
from app.ai.endpoint import checked_endpoint
from app.ai.storage import Connection


@pytest.mark.parametrize(
    "url", ["http://example.com", "https://127.0.0.1/v1", "https://user:pass@example.com/v1"]
)
async def test_bad_endpoint(url):
    with pytest.raises(AIError):
        await checked_endpoint(url)


async def test_address_pinning():
    with patch("app.ai.endpoint.validate_public_url", AsyncMock(return_value="93.184.216.34")):
        endpoint, headers, extensions = await checked_endpoint("https://example.com/v1")
    assert endpoint == "https://93.184.216.34/v1/chat/completions"
    assert headers["Host"] == "example.com" and extensions["sni_hostname"] == "example.com"


async def test_redirect_is_never_followed():
    store = AsyncMock()
    store.finish.return_value = None
    store.load.return_value = Connection(
        "https://example.com/v1", "test", "mock-key", "Промпт", Options(retries=0)
    )
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(307, headers={"Location": "https://127.0.0.1/private"})

    with pytest.raises(AIError, match="http_307"):
        await AIClient(store, transport=httpx.MockTransport(handler)).generate(
            Task.summary, PublicNews(title="Тест", text="Текст")
        )
    assert len(calls) == 1
