import logging
from ipaddress import ip_address
from time import perf_counter

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("http.access")


class AccessLog:
    def __init__(self, app: ASGIApp, *, tunnel: bool = False):
        self.app = app
        self.tunnel = tunnel

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        peer = (scope.get("client") or ("-", 0))[0]
        if self.tunnel:
            peer = Headers(scope=scope).get("cf-connecting-ip", "-")
        elif peer == "127.0.0.1" and scope["path"] == "/health":
            return await self.app(scope, receive, send)
        try:
            client = str(ip_address(peer))
        except ValueError:
            client = "-"
        start = perf_counter()
        status = 500

        async def record_status(message: Message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, record_status)
        finally:
            # Only log registered path templates, never raw URLs or request data.
            path = getattr(scope.get("route"), "path", None)
            if not path and scope["path"].startswith("/admin/static/"):
                path = "/admin/static/*"
            if not path and scope["path"] in {
                "/admin", "/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"
            }:
                path = scope["path"]
            method = scope["method"]
            logger.info(
                "%s %s %s %d %.1fms",
                client, method if method.isalpha() else "-", path or "<unmatched>",
                status, (perf_counter() - start) * 1000,
            )
