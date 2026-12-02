"""Structured (JSON) logging with secret redaction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

REDACTED = "***REDACTED***"

# key=value / "key": "value" / header-style patterns for sensitive fields.
_SENSITIVE_KEYS = r"(?:api[_-]?key|secret|signature|token|password|x-bx-apikey|authorization)"
_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"(?i)({_SENSITIVE_KEYS}[\"']?\s*[:=]\s*[\"']?)([^\s\"'&,}}]+)"),
)


class SecretRedactor:
    """Redacts registered secret values and common key/value secret patterns."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = {s for s in secrets if s}

    def register(self, secret: str) -> None:
        if secret:
            self._secrets.add(secret)

    def redact(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, REDACTED)
        for pattern in _PATTERNS:
            text = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
        return text


class RedactingFilter(logging.Filter):
    def __init__(self, redactor: SecretRedactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redactor.redact(record.getMessage())
        record.args = None
        return True


class JsonFormatter(logging.Formatter):
    def __init__(self, redactor: SecretRedactor) -> None:
        super().__init__()
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self._redactor.redact(self.formatException(record.exc_info))
        return self._redactor.redact(json.dumps(payload, ensure_ascii=False))


def setup_logging(
    level: int = logging.INFO,
    secrets: Iterable[str] = (),
    handler: logging.Handler | None = None,
) -> SecretRedactor:
    """Configure root logging: JSON lines, UTC timestamps, secrets redacted."""
    redactor = SecretRedactor(secrets)
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    h = handler if handler is not None else logging.StreamHandler()
    h.setFormatter(JsonFormatter(redactor))
    h.addFilter(RedactingFilter(redactor))
    root.addHandler(h)
    root.setLevel(level)
    return redactor
