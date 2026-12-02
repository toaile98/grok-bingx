"""Read-only BingX VST REST client (public market-data endpoints only).

Sprint 2 scope: no signed endpoints, no order endpoints, no credentials. Every request goes
through :func:`build_guarded_client`, so only the allowlisted VST host can be reached.

Endpoint paths and response envelope come from the BingX-API api-ai-skills reference
(see ``docs/api_verification.md`` for sources and verification status).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL, build_guarded_client


class BingXAPIError(RuntimeError):
    """The gateway returned a non-zero ``code`` in the response envelope."""

    def __init__(self, code: int, msg: str, path: str) -> None:
        super().__init__(f"BingX error {code} on {path}: {msg}")
        self.code = code
        self.msg = msg
        self.path = path


@dataclass(frozen=True)
class ContractSpec:
    symbol: str
    asset: str
    currency: str
    status: int
    api_open_allowed: bool
    api_close_allowed: bool
    quantity_precision: int
    price_precision: int
    min_quantity: Decimal
    min_notional_usdt: Decimal
    maker_fee_rate: Decimal
    taker_fee_rate: Decimal
    maintain_time_ms: int
    off_time_ms: int


@dataclass(frozen=True)
class Candle:
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(frozen=True)
class FundingRate:
    symbol: str
    funding_rate: Decimal
    funding_time_ms: int
    mark_price: Decimal


@dataclass(frozen=True)
class Ticker:
    symbol: str
    last_price: Decimal
    high_price: Decimal
    low_price: Decimal
    volume: Decimal
    price_change_percent: Decimal
    close_time_ms: int


def _dec(value: Any) -> Decimal:
    # str() first so a JSON float such as 0.0001 becomes Decimal("0.0001"), not a binary float.
    return Decimal(str(value))


def _unwrap(payload: Any, path: str) -> Any:
    if not isinstance(payload, dict) or "code" not in payload:
        raise BingXAPIError(-1, f"malformed envelope: {str(payload)[:200]}", path)
    if payload["code"] != 0:
        raise BingXAPIError(int(payload["code"]), str(payload.get("msg", "")), path)
    return payload.get("data")


class BingXVSTClient:
    """Public, read-only client bound to the VST host. No base URL parameter by design."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._http = build_guarded_client(transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        response = self._http.get(f"{self.base_url}{path}", params=params)
        response.raise_for_status()
        return _unwrap(response.json(), path)

    def server_time_ms(self) -> int:
        data = self._get("/openApi/swap/v2/server/time")
        return int(data["serverTime"])

    def contracts(self, symbol: str | None = None) -> list[ContractSpec]:
        params = {"symbol": symbol} if symbol else None
        data = self._get("/openApi/swap/v2/quote/contracts", params)
        return [self._parse_contract(item) for item in data or []]

    def klines(
        self,
        symbol: str,
        interval: str,
        limit: int = 500,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list[Candle]:
        """Klines, newest first as returned by BingX (verified on VST 2026-12-02).

        With ``start_ms``/``end_ms`` the range is honored (verified: 24 hourly bars for one day).
        Max 1000 bars per call.
        """
        params = {"symbol": symbol, "interval": interval, "limit": str(limit)}
        if start_ms is not None:
            params["startTime"] = str(start_ms)
        if end_ms is not None:
            params["endTime"] = str(end_ms)
        # VST returns ``data: null`` for windows with no bars; treat that as empty, not as an error.
        data = self._get("/openApi/swap/v3/quote/klines", params) or []
        return [
            Candle(
                open_time_ms=int(row["time"]),
                open=_dec(row["open"]),
                high=_dec(row["high"]),
                low=_dec(row["low"]),
                close=_dec(row["close"]),
                volume=_dec(row["volume"]),
            )
            for row in data
        ]

    def funding_rates(self, symbol: str, limit: int = 100) -> list[FundingRate]:
        data = self._get(
            "/openApi/swap/v2/quote/fundingRate",
            {"symbol": symbol, "limit": str(limit)},
        )
        return [
            FundingRate(
                symbol=str(row["symbol"]),
                funding_rate=_dec(row["fundingRate"]),
                funding_time_ms=int(row["fundingTime"]),
                mark_price=_dec(row["markPrice"]),
            )
            for row in data or []
        ]

    def funding_history(
        self, symbol: str, start_ms: int, end_ms: int, window_days: int = 30
    ) -> list[FundingRate]:
        """Funding settlements in ``[start_ms, end_ms)``, paged in windows.

        Verified on VST 2026-12-02: a 30-day window returns about 90 settlements (8h cadence).
        Duplicates across windows are removed; the result is sorted ascending.
        """
        if end_ms <= start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        step = window_days * 24 * 3600 * 1000
        seen: dict[int, FundingRate] = {}
        cursor = start_ms
        while cursor < end_ms:
            upper = min(cursor + step, end_ms)
            for rate in self.funding_rates_range(symbol, cursor, upper):
                seen[rate.funding_time_ms] = rate
            cursor = upper
        return [seen[t] for t in sorted(seen)]

    def funding_rates_range(self, symbol: str, start_ms: int, end_ms: int) -> list[FundingRate]:
        data = self._get(
            "/openApi/swap/v2/quote/fundingRate",
            {"symbol": symbol, "startTime": str(start_ms), "endTime": str(end_ms), "limit": "1000"},
        )
        return [
            FundingRate(
                symbol=str(row["symbol"]),
                funding_rate=_dec(row["fundingRate"]),
                funding_time_ms=int(row["fundingTime"]),
                mark_price=_dec(row["markPrice"]),
            )
            for row in data or []
        ]

    def contract(self, symbol: str) -> ContractSpec:
        (spec,) = self.contracts(symbol)
        return spec

    def ticker(self, symbol: str) -> Ticker:
        row = self._get("/openApi/swap/v2/quote/ticker", {"symbol": symbol})
        return Ticker(
            symbol=str(row["symbol"]),
            last_price=_dec(row["lastPrice"]),
            high_price=_dec(row["highPrice"]),
            low_price=_dec(row["lowPrice"]),
            volume=_dec(row["volume"]),
            price_change_percent=_dec(row["priceChangePercent"]),
            close_time_ms=int(row["closeTime"]),
        )

    def trading_rules(self, symbol: str, timestamp_ms: int) -> dict[str, Any]:
        """Per-contract limits (``minSizeUsd``, ``maxNumOrder``, price bands).

        Documented as GET with a ``timestamp`` and no signature. Returned as raw strings so the
        caller decides how to parse; nothing here is used for sizing yet.
        """
        data = self._get(
            "/openApi/swap/v1/tradingRules",
            {"symbol": symbol, "timestamp": str(timestamp_ms)},
        )
        if not isinstance(data, dict):
            raise BingXAPIError(
                -1, "tradingRules: unexpected data shape", "/openApi/swap/v1/tradingRules"
            )
        return data

    @staticmethod
    def _parse_contract(row: dict[str, Any]) -> ContractSpec:
        return ContractSpec(
            symbol=str(row["symbol"]),
            asset=str(row["asset"]),
            currency=str(row["currency"]),
            status=int(row["status"]),
            api_open_allowed=str(row["apiStateOpen"]).lower() == "true",
            api_close_allowed=str(row["apiStateClose"]).lower() == "true",
            quantity_precision=int(row["quantityPrecision"]),
            price_precision=int(row["pricePrecision"]),
            min_quantity=_dec(row["tradeMinQuantity"]),
            min_notional_usdt=_dec(row["tradeMinUSDT"]),
            maker_fee_rate=_dec(row["makerFeeRate"]),
            taker_fee_rate=_dec(row["takerFeeRate"]),
            maintain_time_ms=int(row.get("maintainTime", 0)),
            off_time_ms=int(row.get("offTime", 0)),
        )
