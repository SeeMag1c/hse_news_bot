import json
import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from app.ai.client import AIClient
from app.ai.contracts import AIError, Options, PublicNews, Task
from app.ai.storage import Connection


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"error": {"code": "insufficient_quota", "message": "private quota"}}, "quota"),
        ({"detail": "Rate limit: tokens per minute, private"}, "tokens_per_minute"),
        ("private: too many concurrent requests", "concurrency"),
        ({"error": {"message": "private", "type": "private"}}, "unspecified"),
        ("private" * 5000, "unspecified"),
    ],
)
async def test_error_metadata_without_payload(body, expected, caplog):
    repo = AsyncMock()
    repo.finish.return_value = None
    repo.load.return_value = Connection(
        "https://example.invalid/v1", "test", "private", "private", Options()
    )
    repo.reserve.return_value = "test-id"

    def handler(request):
        return httpx.Response(
            429,
            content=json.dumps(body),
            headers={
                "X-Request-ID": "0123456789abcdef",
                "Retry-After": "83",
                "X-RateLimit-Remaining-Requests": "0",
                "X-RateLimit-Limit-Tokens": "private",
                "Set-Cookie": "private",
            },
        )

    with caplog.at_level(logging.INFO), pytest.raises(AIError, match="http_429"):
        await AIClient(repo, transport=httpx.MockTransport(handler)).generate(
            Task.summary, PublicNews(title="private", text="private")
        )
    d = repo.finish.call_args.kwargs["diagnostics"]
    assert d["http"] == 429 and d["request_id"] == "0123456789abcdef"
    assert d["ratelimit-remaining-requests"] == "0" and d["delay_s"] == 83
    assert expected in d["signals"]
    assert "private" not in json.dumps(d) + caplog.text


async def test_validation_records_only_known_fields(caplog):
    repo = AsyncMock()
    repo.finish.return_value = None
    repo.load.return_value = Connection(
        "https://example.invalid/v1", "test", "private", "private", Options()
    )

    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"categories":"private"}'}}
                ]
            },
        )

    with caplog.at_level(logging.INFO), pytest.raises(AIError, match="schema_mismatch"):
        await AIClient(repo, transport=httpx.MockTransport(handler)).generate(
            Task.classification, PublicNews(title="T", text="private")
        )
    d = repo.finish.call_args.kwargs["diagnostics"]
    assert d["field"] == "categories" and d["validation"] == "list_type" and d["finish"] == "stop"
    assert "private" not in json.dumps(d) + caplog.text
