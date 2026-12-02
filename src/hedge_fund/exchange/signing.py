"""Request signing for BingX signed endpoints (HMAC-SHA256 over the sorted query string).

Pure functions, no I/O. Values that could break the signed string are rejected before signing,
so the bytes that are signed are exactly the bytes that are sent.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping

# Characters that would make the query string ambiguous. Rejected, never escaped.
FORBIDDEN_CHARS: frozenset[str] = frozenset("&=?#\r\n")


class SigningError(ValueError):
    """Raised when a parameter cannot be signed safely."""


def build_query(params: Mapping[str, str]) -> str:
    """Return ``k=v&...`` with keys sorted alphabetically. Fails on ambiguous characters."""
    parts: list[str] = []
    for key in sorted(params):
        value = params[key]
        for text in (key, value):
            if any(ch in FORBIDDEN_CHARS for ch in text):
                raise SigningError(f"parameter {key!r} contains a forbidden character")
        parts.append(f"{key}={value}")
    return "&".join(parts)


def sign_query(secret: str, query: str) -> str:
    """Lowercase hex HMAC-SHA256 of ``query`` keyed with ``secret``."""
    if not secret:
        raise SigningError("empty secret")
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
