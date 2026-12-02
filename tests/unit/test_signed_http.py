from collections.abc import Callable
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from hedge_fund.exchange.bingx_rest import BingXAPIError
from hedge_fund.exchange.signed_http import BingXRateLimitError, SignedHTTP
from hedge_fund.exchange.signing import build_query, sign_query

PATH = "/openApi/swap/v3/user/balance"
TIME_PATH = "/openApi/swap/v2/server/time"


def ok(data: object) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "msg": "", "data": data})


def err(code: int, msg: str = "boom") -> httpx.Response:
    return httpx.Response(200, json={"code": code, "msg": msg, "data": None})


class Script:
    """Serves queued responses (or raises queued exceptions) in order and records requests."""

    def __init__(self, *items: httpx.Response | Exception) -> None:
        self.queue = list(items)
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def query(self, index: int) -> dict[str, str]:
        return dict(parse_qsl(urlsplit(str(self.seen[index].url)).query))


def make(
    script: Script,
    *,
    clock: Callable[[], int] = lambda: 1000,
    sleeps: list[float] | None = None,
    **kwargs: object,
) -> SignedHTTP:
    sleeps = sleeps if sleeps is not None else []
    options: dict[str, object] = {"min_interval_s": 0.0, "sleep": sleeps.append}
    options.update(kwargs)
    return SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(script),
        clock_ms=clock,
        **options,  # type: ignore[arg-type]
    )


def test_sync_server_time_sets_offset_used_in_timestamps() -> None:
    script = Script(ok({"serverTime": 6000}), ok({}))
    http = make(script)
    assert http.sync_server_time() == 5000
    http.request("GET", PATH)
    assert script.query(1)["timestamp"] == "6000"


@pytest.mark.parametrize("code", [100421, 109400])
def test_timestamp_rejection_resyncs_once_and_retries_even_for_post(code: int) -> None:
    script = Script(err(code), ok({"serverTime": 9000}), ok({"x": 1}))
    http = make(script)
    assert http.request("POST", PATH, {"a": "1"}) == {"x": 1}
    assert [urlsplit(str(r.url)).path for r in script.seen] == [PATH, TIME_PATH, PATH]
    assert script.query(2)["timestamp"] == "9000"


def test_second_timestamp_rejection_is_raised() -> None:
    script = Script(err(100421), ok({"serverTime": 9000}), err(100421))
    with pytest.raises(BingXAPIError) as info:
        make(script).request("GET", PATH)
    assert info.value.code == 100421
    assert len(script.seen) == 3


def test_rate_limit_parses_unblock_time_and_blocks_path_locally() -> None:
    script = Script(err(100410, "Too many requests, unblocked after 1796205999000"))
    http = make(script)
    with pytest.raises(BingXRateLimitError) as info:
        http.request("GET", PATH)
    assert info.value.retry_after_ms == 1796205999000
    with pytest.raises(BingXRateLimitError):
        http.request("GET", PATH)
    assert len(script.seen) == 1  # second call never reached the network


def test_rate_limit_cooldown_expires() -> None:
    now = [1000]
    script = Script(err(100410, "unblocked after 1796205999000"), ok({"fine": True}))
    http = make(script, clock=lambda: now[0])
    with pytest.raises(BingXRateLimitError):
        http.request("GET", PATH)
    now[0] = 1796206000000
    assert http.request("GET", PATH) == {"fine": True}


def test_rate_limit_without_timestamp_uses_default_cooldown() -> None:
    script = Script(err(100410, "slow down"))
    http = make(script, default_cooldown_s=5.0)
    with pytest.raises(BingXRateLimitError) as info:
        http.request("GET", PATH)
    assert info.value.retry_after_ms == 6000  # clock 1000 + 5000


def test_get_retries_server_errors_with_backoff() -> None:
    sleeps: list[float] = []
    script = Script(httpx.Response(500), httpx.Response(500), ok(1))
    assert make(script, sleeps=sleeps).request("GET", PATH) == 1
    assert sleeps == [0.5, 1.0]


def test_get_gives_up_after_configured_attempts() -> None:
    script = Script(httpx.Response(500), httpx.Response(500), httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        make(script).request("GET", PATH)
    assert len(script.seen) == 3


def test_get_retries_transient_exchange_codes() -> None:
    script = Script(err(109500), ok(2))
    assert make(script).request("GET", PATH) == 2


def test_client_errors_are_not_retried() -> None:
    script = Script(httpx.Response(400), ok(1))
    with pytest.raises(httpx.HTTPStatusError):
        make(script).request("GET", PATH)
    assert len(script.seen) == 1


def test_post_is_never_retried_on_server_error() -> None:
    script = Script(httpx.Response(500), ok(1))
    with pytest.raises(httpx.HTTPStatusError):
        make(script).request("POST", PATH)
    assert len(script.seen) == 1


def test_post_is_never_retried_on_transport_error() -> None:
    script = Script(httpx.ConnectError("down"), ok(1))
    with pytest.raises(httpx.ConnectError):
        make(script).request("POST", PATH)
    assert len(script.seen) == 1


def test_json_value_is_signed_raw_and_sent_percent_encoded() -> None:
    script = Script(ok({}))
    stop = '{"type":"STOP_MARKET","stopPrice":1.5}'
    make(script).request("POST", PATH, {"stopLoss": stop})
    url = str(script.seen[0].url)
    assert "{" not in url and "%7B" in url
    params = script.query(0)
    signature = params.pop("signature")
    assert params["stopLoss"] == stop
    assert signature == sign_query("secret", build_query(params))


def test_requests_are_spaced_by_min_interval() -> None:
    sleeps: list[float] = []
    script = Script(ok(1), ok(2))
    http = make(script, sleeps=sleeps, min_interval_s=1.0, monotonic=lambda: 100.0)
    http.request("GET", PATH)
    http.request("GET", PATH)
    assert sleeps == [1.0]


def test_recv_window_is_capped_at_5000() -> None:
    with pytest.raises(ValueError, match="recv_window_ms"):
        SignedHTTP("k", "s", recv_window_ms=6000)


def test_missing_key_sends_no_header() -> None:
    script = Script(err(100413, "missing key"))
    http = SignedHTTP(
        "", "secret", httpx.MockTransport(script), clock_ms=lambda: 1, min_interval_s=0.0
    )
    with pytest.raises(BingXAPIError) as info:
        http.request("GET", PATH)
    assert info.value.code == 100413
    assert "X-BX-APIKEY" not in script.seen[0].headers
