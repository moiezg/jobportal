"""Shared helpers for job sources."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import httpx

from ..config import Settings


class SourceSkipped(Exception):
    """Raised when a source is not configured or is rate-limited by design."""


def make_client(settings: Settings) -> httpx.Client:
    contact = settings.contact_email or "personal-use"
    return httpx.Client(
        timeout=httpx.Timeout(25.0, connect=10.0),
        headers={"User-Agent": f"JobPortal/1.0 (personal job search; contact: {contact})"},
        follow_redirects=True,
    )


def polite_sleep(seconds: float = 1.0) -> None:
    time.sleep(seconds)


def iso_from_epoch(ts) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def iso_from_ms(ms) -> str | None:
    try:
        return iso_from_epoch(float(ms) / 1000.0)
    except (TypeError, ValueError):
        return None


def norm_date(value) -> str | None:
    """Best-effort ISO-8601 string from an API date field."""
    if not value:
        return None
    s = str(value).strip().replace(" ", "T", 1) if re.match(r"\d{4}-\d{2}-\d{2} \d", str(value)) else str(value).strip()
    if not re.match(r"\d{4}-\d{2}-\d{2}", s):
        return None
    return s


_SECRET_PARAM = re.compile(r"(app_key|app_id|api_key|key|token)=[^&\s'\"]+", re.I)


def describe_error(exc: Exception) -> str:
    """Short, secret-free description of a failure (httpx errors embed full URLs)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPError):
        return f"network error ({type(exc).__name__})"
    return _SECRET_PARAM.sub(r"\1=***", f"{type(exc).__name__}: {exc}")[:200]
