import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from app.ai.contracts import RESULTS, AIError, PublicNews, Task
from app.ai.diagnostics import error_signals, read_error, response_metadata
from app.ai.endpoint import checked_endpoint
from app.ai.prompts import BOUNDARY
from app.ai.storage import AIStore

logger = logging.getLogger(__name__)


def retry_delay(header: str | None) -> int:
    if header:
        try:
            if header.isascii() and header.isdigit():
                seconds = int(header)
            else:
                seconds = ceil((parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds())
            return max(1, min(seconds, 86400))
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


def parse_choice(choice: dict, result_type, details: dict):
    reason = choice.get("finish_reason")
    if reason is not None:
        details["finish"] = (
            reason
            if reason
            in (
                "length",
                "stop",
                "content_filter",
                "blacklist",
                "safety",
                "tool_calls",
                "function_call",
            )
            else "other"
        )
    if reason == "length":
        raise AIError("output_truncated")
    if reason in ("content_filter", "blacklist", "safety"):
        raise AIError("content_filtered")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise AIError("invalid_envelope")
    if message.get("refusal"):
        raise AIError("model_refusal")
    content = message.get("content")
    if content is None or (isinstance(content, str) and not content.strip()):
        raise AIError("empty_content")
    if not isinstance(content, str):
        raise AIError("invalid_content_type")
    details["content_chars"] = len(content)
    content = content.strip().removeprefix("\ufeff").strip()
    # Only unwrap a single complete Markdown block. Never extract JSON from arbitrary prose.
    first, separator, rest = content.partition("\n")
    if separator and first.strip().lower() in {"```", "```json"} and rest.endswith("```"):
        details["wrapper"] = "markdown"
        content = rest[:-3].strip()
    try:
        return result_type.model_validate_json(content, strict=True)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_context=False)[0]
        kind = issue["type"]
        details["validation"] = kind
        if issue["loc"] and issue["loc"][0] in result_type.model_fields:
            details["field"] = issue["loc"][0]
        raise AIError("invalid_json" if kind == "json_invalid" else "schema_mismatch") from None


class AIClient:
    def __init__(self, store: AIStore, *, transport: httpx.AsyncBaseTransport | None = None):
        self.store, self.transport = store, transport

    async def check_connection(self, task: Task, *, allow_test_request: bool = False) -> bool:
        if not allow_test_request:
            raise AIError("test_connection_not_authorized")
        await self.generate(
            task,
            PublicNews(title="Тест", text="Тестовая публикация для проверки API."),
            wait_for_slot=False,
        )
        return True

    async def generate(self, task: Task, news: PublicNews, *, wait_for_slot: bool = True):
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
        instruction = BOUNDARY + connection.prompt
        if task == Task.summary:
            instruction += (
                "\nОбязательное правило для поля summary имеет приоритет над стилем: "
                "скопируй от 2 до 4 полных предложений из text дословно. "
                "Не сокращай, не переводи и не объединяй предложения. Лимит указан в topic."
            )
        instruction += "\nВерни 1 объект JSON без Markdown и пояснений. Схема: "
        payload = {
            "model": connection.model,
            "messages": [
                {
                    "role": "system",
                    "content": instruction + json.dumps(schema, ensure_ascii=False),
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
                endpoint, host_headers, extensions = await checked_endpoint(
                    connection.base_url, mock=isinstance(self.transport, httpx.MockTransport)
                )
                try:
                    identity = await self.store.reserve(task, connection, wait=wait_for_slot)
                except AIError as exc:
                    logger.info(
                        "AI local gate task=%s status=%s delay_s=%s",
                        task.value,
                        exc.code,
                        exc.retry_after,
                    )
                    raise
                details = {"attempt": attempt + 1, "mode": options.output_mode}
                started = time.monotonic()
                usage, status = {}, "success"
                error = None
                try:
                    async with asyncio.timeout(options.timeout) as budget:
                        async with client.stream(
                            "POST",
                            endpoint,
                            json=payload,
                            headers={**host_headers, "Authorization": "Bearer " + connection.key},
                            extensions=extensions,
                            timeout=options.timeout,
                        ) as response:
                            response_metadata(response, details)
                            if response.status_code != 200:
                                # Status is authoritative even when the error body stalls.
                                budget.reschedule(None)
                                await read_error(response, details)
                            if response.status_code == 429:
                                details["retry_header"] = (
                                    "present" if "retry-after" in response.headers else "absent"
                                )
                                raise AIError(
                                    "http_429",
                                    retry_after=retry_delay(response.headers.get("Retry-After")),
                                )
                            if response.status_code != 200:
                                raise AIError(
                                    "http_" + str(response.status_code),
                                    retryable=response.status_code >= 500,
                                )
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > 2_000_000:
                                    raise AIError("response_too_large")
                        data = json.loads(body)
                        usage = data.get("usage") or {}
                        if data.get("error"):
                            error_signals(data, details)
                            raise AIError("provider_error")
                        if data.get("choices") == []:
                            raise AIError("empty_choices")
                        result = parse_choice(data["choices"][0], result_type, details)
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
                    error = AIError("invalid_envelope")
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
                    if error and error.retry_after:
                        details["delay_s"] = error.retry_after
                    delay = await self.store.finish(
                        identity,
                        status,
                        duration,
                        usage if isinstance(usage, dict) else {},
                        diagnostics=details,
                        connection=connection,
                        retry_after=error.retry_after if error else None,
                    )
                    if error and delay is not None:
                        error.retry_after = delay
                        details["delay_s"] = delay
                    logger.info(
                        "AI request id=%s task=%s status=%s duration_ms=%s details=%s",
                        identity,
                        task.value,
                        status,
                        duration,
                        json.dumps(details),
                    )
                if not error.retryable or attempt == options.retries:
                    raise error
                await asyncio.sleep(min(2**attempt, 30))
