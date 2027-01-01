"""Host allowlist and cross-origin checks in front of every HTTP route and WebSocket."""
from __future__ import annotations

import ipaddress
import json
import socket
from typing import Any, Iterable, Optional, Tuple
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_loopback_address(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _parse_authority(value: str) -> Optional[Tuple[str, Optional[int]]]:
    """Strictly split 'host[:port]'; None when malformed."""
    if not value or any(c in value for c in "/\\?#@ \t"):
        return None
    try:
        parts = urlsplit("//" + value)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or parts.netloc != value:
        return None
    return host.rstrip("."), port


class LocalAccessMiddleware:
    """Pure ASGI, so that it covers WebSocket as well as HTTP scopes."""

    def __init__(self, app: Any, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        name = socket.gethostname().lower()
        self._allowed = {"localhost", name, f"{name}.local"}
        self._allowed.update(h.strip().lower().rstrip(".") for h in allowed_hosts if h.strip())

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        if kind == "http":
            send = self._with_security_headers(send)

        headers: dict = {}
        for raw_name, raw_value in scope.get("headers") or []:
            headers.setdefault(raw_name.decode("latin-1").lower(), []).append(raw_value.decode("latin-1"))
        client = scope.get("client")
        path = scope.get("path") or "/"

        host_values = headers.get("host") or []
        authority = _parse_authority(host_values[0]) if len(host_values) == 1 else None
        if authority is None or not self._host_allowed(authority[0], client):
            await self._reject(kind, send, 400, "Host not allowed. Restart with --allowed-host <name> to permit it.")
            return

        default_port = 443 if scope.get("scheme") in ("https", "wss") else 80
        if not self._same_origin(headers, path, authority, default_port):
            await self._reject(kind, send, 403, "Cross-origin request refused.")
            return

        await self.app(scope, receive, send)

    # ---------- Checks ----------

    def _host_allowed(self, host: str, client: Any) -> bool:
        # IP literals are safe against DNS rebinding, which needs a domain name
        if host in self._allowed or is_ip_literal(host):
            return True
        # The in-process test client; a real socket can never report this peer name
        return host == "testserver" and bool(client) and client[0] == "testclient"

    def _same_origin(self, headers: dict, path: str, authority: Tuple[str, Optional[int]], default_port: int) -> bool:
        if path == "/ws" or path == "/api" or path.startswith("/api/"):
            if any(v.lower() in ("cross-site", "same-site") for v in headers.get("sec-fetch-site", [])):
                return False
        host, port = authority
        for origin in headers.get("origin", []):
            try:
                parts = urlsplit(origin)
            except ValueError:
                return False
            if parts.scheme not in ("http", "https") or parts.path or parts.query or parts.fragment:
                return False
            parsed = _parse_authority(parts.netloc)
            if parsed is None or parsed[0] != host:
                return False
            if (parsed[1] or (443 if parts.scheme == "https" else 80)) != (port or default_port):
                return False
        return True

    # ---------- Responses ----------

    async def _respond(self, send: Any, status: int, text: str, content_type: str, extra: Any = ()) -> None:
        body = text.encode("utf-8")
        headers = [
            (b"content-type", content_type.encode("ascii")),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            *extra,
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _reject(self, kind: str, send: Any, status: int, detail: str) -> None:
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await self._respond(send, status, json.dumps({"detail": detail}), "application/json")

    @staticmethod
    def _with_security_headers(send: Any) -> Any:
        async def wrapped(message: Any) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["Content-Security-Policy"] = "frame-ancestors 'none'"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
            await send(message)

        return wrapped
