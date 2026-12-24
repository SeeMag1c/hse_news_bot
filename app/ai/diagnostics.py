"""Only allowlisted metadata leaves this module. Never log provider text."""

import asyncio
import json
import re

import httpx

# Preserve evidence of a reason, without trusting arbitrary error messages.
SIGNALS = {
    "tokens_per_minute": ("tokens per minute", "tokens/min", "tpm", "токенов в минуту"),
    "requests_per_minute": ("requests per minute", "requests/min", "rpm", "запросов в минуту"),
    "requests_per_second": ("requests per second", "rps", "запросов в секунду"),
    "daily": ("per day", "daily", "за сутки", "в сутки", "суточн"),
    "concurrency": ("concurren", "parallel", "одновременн"),
    "billing": ("insufficient balance", "billing", "payment required", "баланс"),
    "quota": ("quota", "квот"),
    "capacity": ("capacity", "overload", "перегруж", "no available replicas"),
    "rate_limit": ("rate limit", "too many requests", "слишком много запросов"),
}
KNOWN_CODES = {
    "rate_limit_exceeded",
    "insufficient_quota",
    "too_many_requests",
    "server_error",
    "resource_exhausted",
    "model_overloaded",
    "quota_exceeded",
    "invalid_request_error",
    "tokens",
    "requests",
    "content_filter",
    "authentication_error",
    "permission_denied",
}


def response_metadata(response: httpx.Response, details: dict) -> None:
    details["http"] = response.status_code
    headers = response.headers
    for name in ("x-request-id", "x-correlation-id", "x-trace-id", "request-id"):
        value = headers.get(name, "")
        if re.fullmatch(
            r"[a-fA-F0-9]{16,64}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value
        ):
            details["request_id"] = value
            break
    for metric in ("limit", "remaining", "reset"):
        for suffix in ("", "-requests", "-tokens"):
            key = "ratelimit-" + metric + suffix
            value = headers.get("x-" + key) or headers.get(key, "")
            if re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?(?:ms|[smhd])?(?:[0-9]{1,5}s)?", value):
                details[key] = value


def error_signals(data: object, details: dict) -> None:
    obj = data.get("error", data) if isinstance(data, dict) else data
    values = []
    if isinstance(obj, dict):
        for key in ("code", "type", "status", "message", "detail", "description"):
            value = obj.get(key)
            if type(value) not in (str, int):
                continue
            value = str(value)[:4096].lower()
            values.append(value)
            if key in ("code", "type", "status") and (
                value in KNOWN_CODES or re.fullmatch(r"-?[0-9]{1,9}", value)
            ):
                details["provider_" + key] = value
    elif isinstance(obj, str):
        values.append(obj[:4096].lower())
    text = " ".join(values).replace("_", " ").replace("-", " ")
    matches = [label for label, hints in SIGNALS.items() if any(h in text for h in hints)]
    details["signals"] = ", ".join(matches) or "unspecified"


async def read_error(response: httpx.Response, details: dict) -> None:
    # A slow, malformed or oversized body must never mask the original HTTP status.
    try:
        async with asyncio.timeout(1):
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=4096):
                body.extend(chunk)
                if len(body) >= 16384:
                    details["body"] = "limit"
                    break
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):
            obj = body.decode("utf-8", errors="replace")
        error_signals(obj, details)
    except (TimeoutError, httpx.HTTPError):
        details["body"] = "unavailable"
