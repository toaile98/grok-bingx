from __future__ import annotations

import json
import logging

import httpx
import pytest

from hedge_fund.monitoring.alerts import (
    Alert,
    AlertDispatcher,
    AlertSendError,
    MemoryAlertSink,
    TelegramAlertSink,
)

TOKEN = "123456:SECRET-TOKEN-VALUE"  # noqa: S105


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000

    def __call__(self) -> int:
        return self.now


def make(repeat_after_s: float = 60.0) -> tuple[AlertDispatcher, MemoryAlertSink, Clock]:
    clock = Clock()
    sink = MemoryAlertSink()
    return AlertDispatcher([sink], clock, repeat_after_s=repeat_after_s), sink, clock


def test_the_same_alert_is_not_repeated_until_the_interval_passes() -> None:
    dispatcher, sink, clock = make()
    assert dispatcher.raise_alert("k", "WARNING", "t", "d") is not None
    clock.now += 30_000
    assert dispatcher.raise_alert("k", "WARNING", "t", "d") is None
    clock.now += 31_000
    assert dispatcher.raise_alert("k", "WARNING", "t", "d") is not None
    assert len(sink.alerts) == 2


def test_a_worse_severity_is_sent_at_once_and_a_milder_one_is_not() -> None:
    dispatcher, sink, _ = make()
    dispatcher.raise_alert("k", "WARNING", "t")
    assert dispatcher.raise_alert("k", "INFO", "t") is None
    assert dispatcher.raise_alert("k", "CRITICAL", "t") is not None
    assert [a.severity for a in sink.alerts] == ["WARNING", "CRITICAL"]


def test_resolving_a_key_lets_the_next_occurrence_through_immediately() -> None:
    dispatcher, sink, _ = make()
    dispatcher.raise_alert("k", "CRITICAL", "t")
    dispatcher.resolve("k")
    assert dispatcher.raise_alert("k", "CRITICAL", "t") is not None
    assert len(sink.alerts) == 2


def test_different_keys_do_not_suppress_each_other() -> None:
    dispatcher, sink, _ = make()
    dispatcher.raise_alert("a", "WARNING", "t")
    dispatcher.raise_alert("b", "WARNING", "t")
    assert len(sink.alerts) == 2


class Broken:
    def send(self, alert: Alert) -> None:
        raise RuntimeError("boom")


def test_a_failing_sink_is_logged_and_never_stops_the_other_sinks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    good = MemoryAlertSink()
    dispatcher = AlertDispatcher([Broken(), good], Clock())
    with caplog.at_level(logging.ERROR, logger="hedge_fund.alerts"):
        dispatcher.raise_alert("k", "CRITICAL", "t", "d")
    assert len(good.alerts) == 1
    assert dispatcher.send_failures == 1
    assert "Broken" in caplog.text


# ------------------------------------------------------------------------------------ telegram
def telegram(handler: httpx.MockTransport) -> TelegramAlertSink:
    return TelegramAlertSink(TOKEN, "42", transport=handler)


def test_telegram_posts_to_the_telegram_host_with_the_chat_and_the_text() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    telegram(httpx.MockTransport(handle)).send(Alert("k", "CRITICAL", "Kill switch", "why", 1))
    (request,) = seen
    assert request.url.host == "api.telegram.org" and request.url.scheme == "https"
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    body = json.loads(request.content)
    assert body["chat_id"] == "42" and body["text"].startswith("[CRITICAL] Kill switch")


def test_a_telegram_failure_carries_no_url_and_no_token() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect to " + str(request.url))

    for handler in (refuse, down):
        with pytest.raises(AlertSendError) as info:
            telegram(httpx.MockTransport(handler)).send(Alert("k", "INFO", "t", "d", 1))
        assert TOKEN not in str(info.value) and "telegram.org" not in str(info.value)


def test_a_dispatcher_survives_a_telegram_outage_without_leaking_the_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect to " + str(request.url))

    dispatcher = AlertDispatcher([telegram(httpx.MockTransport(down))], Clock())
    with caplog.at_level(logging.ERROR, logger="hedge_fund.alerts"):
        dispatcher.raise_alert("k", "CRITICAL", "t")
    assert TOKEN not in caplog.text and dispatcher.send_failures == 1


def test_telegram_needs_a_token_and_a_chat() -> None:
    with pytest.raises(ValueError):
        TelegramAlertSink("", "42")
    with pytest.raises(ValueError):
        TelegramAlertSink(TOKEN, " ")


def test_a_very_long_alert_is_cut_to_fit_telegram() -> None:
    assert len(Alert("k", "INFO", "t", "x" * 10_000, 1).text()) <= 3500
