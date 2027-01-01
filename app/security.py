"""Local access control: auth token storage plus Host / Origin / auth checks for HTTP and WebSocket."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from typing import Iterable

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketClose

SESSION_COOKIE = "sahara_session"
TOKEN_FILENAME = "auth_token"

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_HOST_RE = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?")
_PUBLIC_PATHS = ("/", "/favicon.ico", "/api/health", "/api/auth/login")

log = logging.getLogger(__name__)


def _read_token(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _restrict_permissions(path: Path) -> None:
    """Make the token file readable by the current user only."""
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
            return
        user = os.environ.get("USERNAME", "")
        if not user:
            raise OSError("USERNAME is not set")
        domain = os.environ.get("USERDOMAIN", "")
        account = f"{domain}\\{user}" if domain else user
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:F"],
            check=True,
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Could not restrict permissions on %s (%s)", path, type(exc).__name__)


def load_or_create_token(data_dir: Path) -> str:
    """Return the persisted access token, generating it on first use."""
    path = Path(data_dir) / TOKEN_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_token(path)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    try:
        path.unlink(missing_ok=True)  # recreate a blank file
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError:
        # Another process won the race: wait for it to finish writing.
        for _ in range(100):
            existing = _read_token(path)
            if existing:
                return existing
            time.sleep(0.1)
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        _restrict_permissions(path)
        fh.write(token)
        fh.flush()
        os.fsync(fh.fileno())
    return token


def session_value(token: str) -> str:
    """Cookie value derived from the token, so the cookie never holds the token itself."""
    return hmac.new(token.encode("utf-8"), b"sahara-session-v1", hashlib.sha256).hexdigest()


def token_matches(candidate: str, expected: str) -> bool:
    return secrets.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


class LocalAccessMiddleware:
    """Pure ASGI middleware (so that it also covers WebSockets): Host, then Origin, then auth."""

    def __init__(self, app, token: str, allowed_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.token = token
        self.session = session_value(token)
        self.allowed_hosts = {h.strip().lower().strip("[]") for h in (*_LOOPBACK_HOSTS, *allowed_hosts) if h.strip()}

    async def __call__(self, scope, receive, send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        conn = HTTPConnection(scope)
        is_ws = kind == "websocket"
        query_token = ""
        if is_ws:
            if scope["path"] == "/ws":
                query_token = conn.query_params.get("token", "")
            scope["query_string"] = b""  # keep the token out of server access logs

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

        path = scope["path"]
        public = not is_ws and (path in _PUBLIC_PATHS or path.startswith("/static/"))
        if not public and not self._authorized(conn, query_token):
            await reject(401, "Authentication required.")
            return

        await self.app(scope, receive, send)

    def _authorized(self, conn: HTTPConnection, query_token: str) -> bool:
        scheme, _, bearer = conn.headers.get("authorization", "").partition(" ")
        candidates = [
            bearer.strip() if scheme.lower() == "bearer" else "",
            conn.headers.get("x-auth-token", ""),
            query_token,
        ]
        if any(c and token_matches(c, self.token) for c in candidates):
            return True
        cookie = conn.cookies.get(SESSION_COOKIE, "")
        return bool(cookie) and token_matches(cookie, self.session)
