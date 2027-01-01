"""Local access control: Host and Origin checks for HTTP and WebSocket."""
from __future__ import annotations

import re
from typing import Iterable

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketClose

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_HOST_RE = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?")


class LocalAccessMiddleware:
    """Pure ASGI middleware (covers HTTP and WebSockets): Host, then Origin checks."""

    def __init__(self, app, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.allowed_hosts = {h.strip().lower().strip("[]") for h in (*_LOOPBACK_HOSTS, *allowed_hosts) if h.strip()}

    async def __call__(self, scope, receive, send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        conn = HTTPConnection(scope)
        is_ws = kind == "websocket"

        async def reject(status: int, detail: str) -> None:
            if is_ws:
                await WebSocketClose(code=1008)(scope, receive, send)
            else:
                await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

        hosts = conn.headers.getlist("host")
        match = _HOST_RE.fullmatch(hosts[0]) if len(hosts) == 1 else None
        if not match or match.group(1).lower().strip("[]") not in self.allowed_hosts:
            await reject(400, "Invalid Host header.")
            return

        origins = conn.headers.getlist("origin")
        if origins and (is_ws or scope["method"] not in ("GET", "HEAD", "OPTIONS")):
            host = hosts[0].lower()
            if len(origins) != 1 or origins[0].lower() not in (f"http://{host}", f"https://{host}"):
                await reject(403, "Cross-origin request rejected.")
                return

        await self.app(scope, receive, send)
