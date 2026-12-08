import asyncio
import ipaddress
from urllib.parse import urlsplit

import httpx

from app.ai.contracts import AIError
from app.utils.security import is_public_ip, validate_public_url


async def checked_endpoint(base_url: str, *, mock: bool = False) -> tuple[str, dict, dict]:
    try:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        url = httpx.URL(base_url.rstrip("/") + "/chat/completions")
        if mock:
            try:
                literal = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                literal = None
            if literal and not is_public_ip(str(literal)):
                raise ValueError
            address = url.host
        else:
            async with asyncio.timeout(10):
                address = await validate_public_url(str(url))
        return (
            str(url.copy_with(host=address)),
            {"Host": url.netloc.decode(), "Connection": "close"},
            {"sni_hostname": url.host},
        )
    except (ValueError, OSError, httpx.InvalidURL):
        raise AIError("unsafe_api_address") from None
