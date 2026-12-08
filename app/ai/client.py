import asyncio
import json
import logging
import time
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from app.ai.contracts import RESULTS, AIError, PublicNews, Task
from app.ai.endpoint import checked_endpoint
from app.ai.prompts import BOUNDARY
from app.ai.storage import AIStore

logger = logging.getLogger(__name__)


class AIClient:
    def __init__(self, store: AIStore, *, transport: httpx.AsyncBaseTransport | None = None):
        self.store, self.transport = store, transport

    async def check_connection(self, task: Task, *, allow_test_request: bool = False) -> bool:
        if not allow_test_request:
            raise AIError("test_connection_not_authorized")
        await self.generate(
            task, PublicNews(title="Тест", text="Тестовая публикация для проверки API.")
        )
        return True

    async def generate(self, task: Task, news: PublicNews):
        connection = await self.store.load(task)
        url = urlsplit(connection.base_url)
        if (
            url.scheme != "https"
            or not url.netloc
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise AIError("invalid_base_url")
        options = connection.options
        result_type = RESULTS[task]
        schema = result_type.model_json_schema()
        payload = {
            "model": connection.model,
            "messages": [
                {
                    "role": "system",
                    "content": BOUNDARY + connection.prompt + "\nСхема: " + json.dumps(schema),
                },
                {"role": "user", "content": news.model_dump_json()},
            ],
        }
        if options.output_mode == "json_object":
            payload["response_format"] = {"type": "json_object"}
        elif options.output_mode == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema},
            }
        if options.temperature is not None:
            payload["temperature"] = options.temperature
        if options.token_parameter != "omit":  # noqa: S105
            payload[options.token_parameter] = options.max_output_tokens
        async with httpx.AsyncClient(
            transport=self.transport, trust_env=False, follow_redirects=False
        ) as client:
            for attempt in range(options.retries + 1):
                endpoint, host_headers, extensions = await checked_endpoint(connection.base_url, mock=isinstance(self.transport, httpx.MockTransport))
                identity = await self.store.reserve(task, connection)
                started = time.monotonic()
                usage, status = {}, "success"
                error = None
                try:
                    async with asyncio.timeout(options.timeout):
                        async with client.stream(
                            "POST",
                            endpoint,
                            json=payload,
                            headers={**host_headers, "Authorization": "Bearer " + connection.key},
                            extensions=extensions,
                            timeout=options.timeout,
                        ) as response:
                            if response.status_code != 200:
                                raise AIError(
                                    "http_" + str(response.status_code),
                                    retryable=response.status_code == 429
                                    or response.status_code >= 500,
                                )
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > 2_000_000:
                                    raise AIError("response_too_large")
                        data = json.loads(body)
                        usage = data.get("usage") or {}
                        choice = data["choices"][0]
                        if choice.get("finish_reason") == "length":
                            raise AIError("output_truncated")
                        result = result_type.model_validate_json(
                            choice["message"]["content"], strict=True
                        )
                        if task == Task.classification and not set(result.categories) <= set(
                            news.categories
                        ):
                            raise AIError("unknown_category")
                        return result
                except (TimeoutError, httpx.TimeoutException, httpx.NetworkError):
                    error = AIError("transport_timeout_or_network", retryable=True)
                except (
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                    AttributeError,
                    ValidationError,
                ):
                    error = AIError("invalid_response")
                except httpx.HTTPError:
                    error = AIError("transport_error", retryable=True)
                except asyncio.CancelledError:
                    error = AIError("cancelled")
                    raise
                except AIError as exc:
                    error = exc
                finally:
                    status = error.code if error else "success"
                    duration = int((time.monotonic() - started) * 1000)
                    await self.store.finish(
                        identity, status, duration, usage if isinstance(usage, dict) else {}
                    )
                    logger.info(
                        "AI request task=%s status=%s duration_ms=%s", task.value, status, duration
                    )
                if not error.retryable or attempt == options.retries:
                    raise error
                await asyncio.sleep(min(2**attempt, 30))
