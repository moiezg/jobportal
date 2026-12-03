"""Single-user authentication: one password, signed session cookie, CSRF tokens."""
from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque

from fastapi import Form, HTTPException, Request


class NotAuthenticated(Exception):
    pass


class NotLocal(Exception):
    """No-login mode refuses requests that don't come from this computer."""


_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def is_local(request: Request) -> bool:
    """From this computer directly (not via a proxy, which could forward anyone)."""
    host = request.client.host if request.client else ""
    proxied = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
    return host in _LOOPBACK and not proxied


def require_login(request: Request) -> None:
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and not settings.require_login:
        if not is_local(request):
            raise NotLocal()
        request.session["auth"] = True        # your own computer: no login page
        return
    if not request.session.get("auth"):
        raise NotAuthenticated()


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def verify_csrf(request: Request, csrf_token: str = Form(default="")) -> None:
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(expected, csrf_token or ""):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token. Reload the page and retry.")


def check_password(supplied: str, expected: str) -> bool:
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


class LoginLimiter:
    """Allow `limit` failed logins per `window` seconds per client address."""

    def __init__(self, limit: int = 5, window: int = 600) -> None:
        self.limit = limit
        self.window = window
        self.failures: dict[str, deque] = defaultdict(deque)

    def _prune(self, ip: str) -> deque:
        q = self.failures[ip]
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, ip: str) -> bool:
        return len(self._prune(ip)) >= self.limit

    def record_failure(self, ip: str) -> None:
        self._prune(ip).append(time.monotonic())

    def reset(self, ip: str) -> None:
        self.failures.pop(ip, None)
