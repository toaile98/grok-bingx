"""Signed HTTP layer for the BingX VST host.

One place for the mechanics every signed call needs: signing, clock offset against the
exchange, retries, and rate-limit cooldown. It carries no endpoint knowledge. The callers
(`BingXVSTReadOnlyAccount`, `BingXVSTTestOrderValidator`) own the allowlists of paths, so what
may be called is decided there, not here.

Rules worth knowing (several learned from running against VST, see docs/api_verification.md):

* Timestamp = local clock + measured offset to the exchange clock (RTT midpoint). A timestamp
  rejection (``100421``) triggers one re-sync and one retry. BingX did not accept that request,
  so the retry cannot duplicate it.
* Only GET is retried on transport errors, HTTP 429/5xx and the transient codes 109500/110500.
  A POST is never retried here: an unknown outcome must be reconciled by the caller.
* ``100410`` (rate limit) parses the unblock time from the message and blocks that path locally
  until then.
* The signature covers the raw sorted values. JSON or array values are percent-encoded only in
  the transmitted URL, never before signing.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

import httpx

from hedge_fund.exchange.bingx_rest import BingXAPIError, _unwrap
from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL, build_guarded_client
from hedge_fund.exchange.signing import build_query, sign_query

API_KEY_HEADER = "X-BX-APIKEY"
SERVER_TIME_PATH = "/openApi/swap/v2/server/time"

CODE_RATE_LIMIT = 100410
# 100421 is the documented "timestamp mismatch" and is what VST returned in our clock-skew test.
# 109400 is documented as a generic invalid-parameter error; another project saw it for timestamp
# problems, so it also triggers one re-sync. A rejected request was not accepted, so one retry
# cannot duplicate it, and a genuinely invalid request simply fails again.
TIMESTAMP_REJECTED_CODES: frozenset[int] = frozenset({100421, 109400})
RETRYABLE_READ_CODES: frozenset[int] = frozenset({109500, 110500})

_UNBLOCK_RE = re.compile(r"unblocked\s+after\s+(\d{10,16})", re.IGNORECASE)


class BingXRateLimitError(BingXAPIError):
    """``100410``. ``retry_after_ms`` is the exchange clock time when the path is usable again."""

    def __init__(self, msg: str, path: str, retry_after_ms: int) -> None:
        super().__init__(CODE_RATE_LIMIT, msg, path)
        self.retry_after_ms = retry_after_ms


def _wire_value(value: str) -> str:
    """Encode only structured values (JSON / arrays) for transmission."""
    return quote(value, safe="") if "[" in value or "{" in value else value


class SignedHTTP:
    """Signs and sends requests to the VST host through the guarded client."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(
        self,
        api_key: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        *,
        clock_ms: Callable[[], int] | None = None,
        recv_window_ms: int = 5000,
        read_attempts: int = 3,
        retry_base_delay_s: float = 0.5,
        min_interval_s: float = 0.5,
        default_cooldown_s: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 0 < recv_window_ms <= 5000:
            raise ValueError("recv_window_ms must be in 1..5000")
        if read_attempts < 1:
            raise ValueError("read_attempts must be at least 1")
        self._api_key = api_key
        self._secret = secret
        self._http = build_guarded_client(transport)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._recv_window_ms = recv_window_ms
        self._read_attempts = read_attempts
        self._retry_base_delay_s = retry_base_delay_s
        self._min_interval_s = min_interval_s
        self._default_cooldown_s = default_cooldown_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._offset_ms = 0
        self._next_slot = 0.0
        self._cooldown_until_ms: dict[str, int] = {}

    def close(self) -> None:
        self._http.close()

    @property
    def offset_ms(self) -> int:
        return self._offset_ms

    def _now_ms(self) -> int:
        return self._clock_ms() + self._offset_ms

    def sync_server_time(self) -> int:
        """Measure exchange-minus-local offset using the round-trip midpoint and store it."""
        sent = self._clock_ms()
        response = self._http.get(f"{self.base_url}{SERVER_TIME_PATH}")
        received = self._clock_ms()
        response.raise_for_status()
        data = _unwrap(response.json(), SERVER_TIME_PATH)
        server = int(data["serverTime"])
        self._offset_ms = server - (sent + received) // 2
        return self._offset_ms

    def request(self, method: str, path: str, params: Mapping[str, str] | None = None) -> Any:
        """Send one signed request and return the unwrapped ``data``."""
        method = method.upper()
        self._raise_if_cooling_down(path)
        attempts = self._read_attempts if method == "GET" else 1
        attempt = 0
        resynced = False
        while True:
            try:
                return self._send_once(method, path, params)
            except BingXRateLimitError:
                raise
            except BingXAPIError as exc:
                if exc.code in TIMESTAMP_REJECTED_CODES and not resynced:
                    resynced = True
                    self.sync_server_time()
                    continue
                if method == "GET" and exc.code in RETRYABLE_READ_CODES and attempt + 1 < attempts:
                    self._backoff(attempt)
                    attempt += 1
                    continue
                raise
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                )
                if method != "GET" or not retryable or attempt + 1 >= attempts:
                    raise
                self._backoff(attempt)
                attempt += 1

    def _send_once(self, method: str, path: str, params: Mapping[str, str] | None) -> Any:
        self._wait_for_slot()
        all_params = {key: str(value) for key, value in (params or {}).items()}
        all_params["recvWindow"] = str(self._recv_window_ms)
        all_params["timestamp"] = str(self._now_ms())
        signature = sign_query(self._secret, build_query(all_params))  # raw, sorted, validated
        sent_query = "&".join(f"{k}={_wire_value(all_params[k])}" for k in sorted(all_params))
        url = f"{self.base_url}{path}?{sent_query}&signature={signature}"
        headers = {API_KEY_HEADER: self._api_key} if self._api_key else {}
        response = self._http.request(method, url, headers=headers)
        response.raise_for_status()
        try:
            data = _unwrap(response.json(), path)
        except BingXAPIError as exc:
            if exc.code == CODE_RATE_LIMIT:
                raise self._rate_limit_error(path, exc.msg) from exc
            raise
        self._cooldown_until_ms.pop(path, None)
        return data

    def _wait_for_slot(self) -> None:
        if self._min_interval_s <= 0:
            return
        now = self._monotonic()
        delay = self._next_slot - now
        if delay > 0:
            self._sleep(delay)
            now = self._monotonic()
        self._next_slot = now + self._min_interval_s

    def _backoff(self, attempt: int) -> None:
        self._sleep(self._retry_base_delay_s * (2**attempt))

    def _rate_limit_error(self, path: str, message: str) -> BingXRateLimitError:
        match = _UNBLOCK_RE.search(message)
        if match:
            retry_after = int(match.group(1))
        else:
            retry_after = self._now_ms() + int(self._default_cooldown_s * 1000)
        retry_after = max(retry_after, self._cooldown_until_ms.get(path, 0))
        self._cooldown_until_ms[path] = retry_after
        return BingXRateLimitError(message, path, retry_after)

    def _raise_if_cooling_down(self, path: str) -> None:
        until = self._cooldown_until_ms.get(path)
        if until is None:
            return
        if self._now_ms() >= until:
            self._cooldown_until_ms.pop(path, None)
            return
        raise BingXRateLimitError(f"endpoint cooldown active until {until}", path, until)
