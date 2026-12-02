"""Operator alerts (plan section 13).

An alert never decides anything and never stops the trading logic: a sink that fails is logged
(without the failing URL, which holds the Telegram token) and the other sinks still run.

* ``AlertDispatcher`` de-duplicates by key: the same alert is not repeated within
  ``repeat_after_s`` unless its severity went up; ``resolve(key)`` re-arms it.
* ``TelegramAlertSink`` talks to ``api.telegram.org`` only (hardcoded, https, no redirects). That
  host is for messages to the operator and has nothing to do with the exchange allowlist in
  ``environment_guard``. It is the only place in ``src/`` that names it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from hedge_fund.monitoring.logging_setup import SecretRedactor

log = logging.getLogger("hedge_fund.alerts")

Severity = Literal["INFO", "WARNING", "CRITICAL"]
_RANK: dict[str, int] = {"INFO": 0, "WARNING": 1, "CRITICAL": 2}

TELEGRAM_HOST = "api.telegram.org"
MAX_TEXT = 3500  # Telegram limit is 4096; keep room for the header


@dataclass(frozen=True)
class Alert:
    key: str  # identity for de-duplication, e.g. "kill_switch" or "discrepancy:BTC-USDT"
    severity: Severity
    title: str
    detail: str
    time_ms: int

    def text(self) -> str:
        return f"[{self.severity}] {self.title}\n{self.detail}"[:MAX_TEXT]


class AlertSink(Protocol):
    def send(self, alert: Alert) -> None: ...


class MemoryAlertSink:
    """Keeps the alerts in a list (tests, and a last-resort record)."""

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.alerts.append(alert)


class LogAlertSink:
    def send(self, alert: Alert) -> None:
        level = {"INFO": logging.INFO, "WARNING": logging.WARNING, "CRITICAL": logging.CRITICAL}
        log.log(level[alert.severity], "ALERT %s: %s - %s", alert.key, alert.title, alert.detail)


class TelegramAlertSink:
    """Sends an alert to one Telegram chat. Failures are reported to the caller as exceptions
    carrying no URL, so the dispatcher can log them safely."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 5.0,
    ) -> None:
        if not token.strip() or not chat_id.strip():
            raise ValueError("Telegram needs both a bot token and a chat id")
        self._token = token
        self._chat_id = chat_id
        self._client = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False)
        self._redactor = SecretRedactor([token])

    def close(self) -> None:
        self._client.close()

    def send(self, alert: Alert) -> None:
        url = f"https://{TELEGRAM_HOST}/bot{self._token}/sendMessage"
        try:
            response = self._client.post(url, json={"chat_id": self._chat_id, "text": alert.text()})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise AlertSendError(f"telegram answered HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            raise AlertSendError(f"telegram unreachable: {type(exc).__name__}") from None


class AlertSendError(RuntimeError):
    """A sink could not deliver. The message never contains a URL or a token."""


class AlertDispatcher:
    def __init__(
        self,
        sinks: Sequence[AlertSink],
        clock_ms: Callable[[], int],
        *,
        repeat_after_s: float = 900.0,
    ) -> None:
        self._sinks = list(sinks)
        self._clock = clock_ms
        self._repeat_ms = int(repeat_after_s * 1000)
        self._last: dict[str, Alert] = {}
        self.send_failures = 0

    def raise_alert(
        self, key: str, severity: Severity, title: str, detail: str = ""
    ) -> Alert | None:
        """Send unless the same key was sent recently at the same or a higher severity."""
        now = self._clock()
        previous = self._last.get(key)
        if (
            previous is not None
            and now - previous.time_ms < self._repeat_ms
            and _RANK[severity] <= _RANK[previous.severity]
        ):
            return None
        alert = Alert(key, severity, title, detail, now)
        self._last[key] = alert
        for sink in self._sinks:
            try:
                sink.send(alert)
            except Exception as exc:  # noqa: BLE001 - an alert must never break the caller
                self.send_failures += 1
                log.error("alert sink %s failed: %s", type(sink).__name__, _safe(exc))
        return alert

    def resolve(self, key: str) -> None:
        """The condition is gone: the next occurrence alerts immediately."""
        self._last.pop(key, None)


def _safe(exc: Exception) -> str:
    return str(exc) if isinstance(exc, AlertSendError) else type(exc).__name__
