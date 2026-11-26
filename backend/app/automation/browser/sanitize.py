"""Sanitize automation logs — never emit passwords, cookies, or raw PII dumps."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(password|passwd|pwd)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"(authorization)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"(bearer)\s+\S+", re.IGNORECASE),
    re.compile(r"(cookie)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"(api[_-]?key)\s*[:=]\s*\S+", re.IGNORECASE),
)


def sanitize_log_message(message: str) -> str:
    """Redact common secret-bearing fragments from a log line."""
    cleaned = message
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(r"\1=[REDACTED]", cleaned)
    return cleaned


def sanitize_url(url: str) -> str:
    """Strip query/fragment that may contain tokens; keep scheme/host/path."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def credentials_configured(username: str | None, password: str | None) -> bool:
    return bool((username or "").strip() and (password or "").strip())
