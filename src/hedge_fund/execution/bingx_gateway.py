"""BingX VST implementation of :class:`~hedge_fund.execution.gateway.ExchangeGateway`.

It maps what the exchange says onto the two failure kinds the Order Manager understands:

* ``GatewayRejectedError``: the exchange definitely did not accept the request (or the request was
  refused before it left the process);
* ``GatewayTimeoutError``: the outcome is unknown. The order may exist. The caller reconciles by
  client order id and never retries blindly.

Anything not recognised is treated as unknown, not as rejected. Treating an unknown error as a
rejection could make the system forget an order that exists.

What is documented but not yet observed on VST is listed in docs/vst_integration.md. The
response field names used below (``executedQty``, ``avgPrice``, ``commission``) are the documented
ones; a response that lacks them makes the order UNKNOWN instead of guessing.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, MutableMapping
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn

import httpx

from hedge_fund.exchange.bingx_rest import BingXAPIError
from hedge_fund.exchange.bingx_vst_trading import (
    BingXVSTTradingApi,
    Side,
    TradingViolationError,
)
from hedge_fund.exchange.order_status import classify_order_status
from hedge_fund.exchange.signed_http import BingXRateLimitError
from hedge_fund.execution.gateway import (
    ExchangeOrder,
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
    StopFill,
)
from hedge_fund.portfolio.netting import ExchangeStop

ZERO = Decimal(0)
STOP_TYPE = "STOP_MARKET"

# A write that failed with one of these may or may not have been executed. 101481 is documented as
# "client order id already used"; on VST a repeated id returned the original order instead (code 0,
# observed), but if the code ever appears an earlier attempt exists: reconcile, do not resubmit.
UNCERTAIN_WRITE_CODES: frozenset[int] = frozenset({100500, 101481, 109500, 110500})

# Observed on VST (2026-12-02, docs/evidence/orders.json): a lookup of an unknown client order id
# returns code 109421 with the message "order not exist". The documentation says 109421 can also
# mean "this endpoint cannot show the order in its current state", so the code alone is not enough:
# the message must say the order does not exist. Anything else is unknown, never "not found".
NOT_FOUND_CODES: frozenset[int] = frozenset({109421})
NOT_FOUND_TEXT = "not exist"


def _decimal(value: object, default: Decimal | None = None) -> Decimal:
    if value is None or value == "":
        if default is not None:
            return default
        raise GatewayTimeoutError("a numeric field is missing in the exchange response")
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise GatewayTimeoutError(f"unreadable number in the exchange response: {value!r}") from exc


def _raise_for_write(exc: Exception) -> NoReturn:
    """Translate a failed write into the right gateway error. Always raises."""
    if isinstance(exc, TradingViolationError):
        raise GatewayRejectedError(f"refused before sending: {exc}") from exc
    if isinstance(exc, BingXRateLimitError):
        raise GatewayRejectedError(f"rate limited: {exc}") from exc
    if isinstance(exc, BingXAPIError):
        if exc.code in UNCERTAIN_WRITE_CODES:
            raise GatewayTimeoutError(f"outcome unknown (code {exc.code}): {exc.msg}") from exc
        raise GatewayRejectedError(f"code {exc.code}: {exc.msg}") from exc
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status >= 500:
            raise GatewayTimeoutError(f"HTTP {status}, outcome unknown") from exc
        raise GatewayRejectedError(f"HTTP {status}") from exc
    if isinstance(exc, httpx.TransportError):
        raise GatewayTimeoutError(
            f"transport error, outcome unknown: {type(exc).__name__}"
        ) from exc
    raise exc


def _raise_for_read(exc: Exception) -> NoReturn:
    """A failed read is never a statement about the exchange state: always 'unknown'."""
    if isinstance(exc, (BingXAPIError, httpx.HTTPError, TradingViolationError)):
        raise GatewayTimeoutError(f"read failed: {type(exc).__name__}: {exc}") from exc
    raise exc


class BingXVSTGateway:
    def __init__(
        self,
        api: BingXVSTTradingApi,
        *,
        clock_ms: Callable[[], int] | None = None,
        not_found_codes: frozenset[int] = NOT_FOUND_CODES,
        stop_ids: MutableMapping[str, str] | None = None,
    ) -> None:
        self._api = api
        self._not_found = not_found_codes
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        # Stops cannot carry a client order id on BingX, so remember the exchange id of the stop
        # we placed. In memory unless the caller passes a persistent mapping
        # (``PersistentStopIds``); without one the id is lost on restart and a stop that fired
        # meanwhile is not reported.
        self._stop_ids: MutableMapping[str, str] = {} if stop_ids is None else stop_ids

    # ------------------------------------------------------------------------------ orders
    def submit_market_order(self, request: OrderRequest) -> ExchangeOrder:
        side: Side = request.side
        try:
            self._api.place_market_order(
                request.symbol,
                side,
                request.quantity,
                request.client_order_id.lower(),
                reduce_only=request.reduce_only,
            )
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_write(exc)
        # The order was accepted. Its fill state comes from a query, not from the POST response.
        try:
            order = self.query_order(request.symbol, request.client_order_id)
        except GatewayTimeoutError as exc:
            raise GatewayTimeoutError(f"order accepted, state unknown: {exc}") from exc
        if order is None:
            raise GatewayTimeoutError("order accepted but not visible yet")
        return order

    def query_order(self, symbol: str, client_order_id: str) -> ExchangeOrder | None:
        try:
            data = self._api.order(symbol, client_order_id=client_order_id.lower())
        except BingXAPIError as exc:
            if exc.code in self._not_found and NOT_FOUND_TEXT in exc.msg.lower():
                return None
            _raise_for_read(exc)
        except (httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_read(exc)
        return self._parse_order(client_order_id, data)

    def cancel_order(self, symbol: str, client_order_id: str) -> ExchangeOrder:
        try:
            self._api.cancel_order(symbol, client_order_id=client_order_id.lower())
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_write(exc)
        order = self.query_order(symbol, client_order_id)
        if order is None:
            raise GatewayTimeoutError("cancel accepted but the order cannot be read back")
        return order

    def _parse_order(self, client_order_id: str, data: Any) -> ExchangeOrder:
        row = _order_row(data)
        returned = str(row.get("clientOrderId") or row.get("clientOrderID") or "")
        if returned and returned.lower() != client_order_id.lower():
            raise GatewayTimeoutError("the exchange returned a different order")
        executed = _decimal(row.get("executedQty"), ZERO)
        average = _decimal(row.get("avgPrice"), ZERO)
        if executed > 0 and average <= 0:
            raise GatewayTimeoutError("fill reported without a price")
        return ExchangeOrder(
            client_order_id=client_order_id,
            exchange_order_id=_order_id(row),
            status=classify_order_status(row.get("status")),
            filled_quantity=executed,
            avg_price=average,
            fee=_fee(row, executed),
        )

    # ---------------------------------------------------------------------------- position
    def net_position(self, symbol: str) -> Decimal:
        try:
            rows = self._api.positions(symbol)
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_read(exc)
        total = ZERO
        for row in rows:
            amount = _decimal(row.get("positionAmt"), ZERO)
            side = str(row.get("positionSide", "")).upper()
            if side == "LONG":
                total += abs(amount)
            elif side == "SHORT":
                total -= abs(amount)
            elif side == "BOTH":
                total += amount
            else:
                raise GatewayTimeoutError(f"unknown position side {side!r}")
        return total

    # ------------------------------------------------------------------------------ stops
    def get_stop(self, symbol: str) -> ExchangeStop | None:
        stops = self._stop_rows(symbol)
        if not stops:
            return None
        if len(stops) > 1:
            raise GatewayRejectedError(
                f"{len(stops)} stop orders in {symbol}: operator must clean up"
            )
        row = stops[0]
        self._remember_stop(symbol, row)
        return _stop_from_row(symbol, row)

    def place_stop(self, stop: ExchangeStop) -> None:
        existing = self._stop_rows(stop.symbol)
        if existing:
            raise GatewayRejectedError(f"{stop.symbol} already has a stop order")
        self._place(stop)

    def replace_stop(self, old: ExchangeStop, new: ExchangeStop) -> None:
        """Move the stop with one cancel-and-replace request, then read the result back.

        VST refuses a second ``closePosition`` stop beside the first (code 110406, observed), so
        "place the new one first" is impossible. The replace is atomic on the exchange side, and
        this method does not trust the response: the open orders decide whether it worked.
        """
        rows = self._stop_rows(old.symbol)
        if len(rows) != 1 or _stop_from_row(old.symbol, rows[0]) != old:
            raise GatewayRejectedError("the stop to replace is not in force")
        old_id = _order_id(rows[0])
        if old_id is None:
            raise GatewayRejectedError("the stop to replace has no order id")
        side, quantity = self._stop_side_and_quantity(new)
        failure: Exception | None = None
        response: Any = None
        try:
            response = self._api.replace_close_position_stop(
                new.symbol, side, old_id, new.stop_price, quantity
            )
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            failure = exc
        if failure is None and (refusal := _replace_refusal(response)) is not None:
            # The exchange answers code 0 even when it did not replace the stop (BTC, 2026-12-03).
            failure = GatewayRejectedError(refusal)
        after = self._stop_rows(new.symbol)  # unreadable -> GatewayTimeoutError, stop is blocked
        landed = _stop_from_row(new.symbol, after[0]) if len(after) == 1 else None
        if landed is not None and landed == new:
            self._remember_stop(new.symbol, after[0])
            if landed.quantity not in (None, quantity):
                raise GatewayRejectedError(
                    f"stop replaced at the right price but covering {landed.quantity}, "
                    f"not the position {quantity}"
                )
            return
        if len(after) == 1 and _stop_from_row(old.symbol, after[0]) == old:
            self._remember_stop(old.symbol, after[0])
            if failure is not None:
                reason = f"the old stop is still in force: {failure}"
            else:
                reason = f"no change; the exchange replied {str(response)[:300]}"
            raise GatewayRejectedError(f"stop replace did not happen ({reason})")
        detail = f" ({failure})" if failure is not None else ""
        raise GatewayRejectedError(
            f"stop replace left {len(after)} stop orders in {new.symbol}: position not protected "
            f"as intended{detail}"
        )

    def cancel_stop(self, symbol: str) -> None:
        for row in self._stop_rows(symbol):
            order_id = _order_id(row)
            if order_id is None:
                raise GatewayRejectedError("a stop order without an id cannot be cancelled")
            try:
                self._api.cancel_order(symbol, order_id=order_id)
            except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
                _raise_for_write(exc)
        # Keep the remembered id: if the stop had already fired, pop_stop_fill still needs it.

    def pop_stop_fill(self, symbol: str) -> StopFill | None:
        order_id = self._stop_ids.get(symbol)
        if order_id is None:
            return None
        try:
            data = self._api.order(symbol, order_id=order_id)
            row = _order_row(data)
            status = classify_order_status(row.get("status"))
            executed = _decimal(row.get("executedQty"), ZERO)
            if status != "FILLED" or executed <= 0:
                return None
            price = _decimal(row.get("avgPrice"))
            fee = _fee(row, executed)
        except (BingXAPIError, httpx.HTTPError, TradingViolationError, GatewayTimeoutError):
            return None  # unknown: the caller keeps the position block until it is resolved
        if price <= 0:
            return None
        self._stop_ids.pop(symbol, None)
        time_ms = int(_decimal(row.get("updateTime"), Decimal(self._clock_ms())))
        return StopFill(symbol, executed, price, fee, time_ms)

    # ------------------------------------------------------------------------- internals
    def _stop_rows(self, symbol: str) -> list[dict[str, Any]]:
        try:
            rows = self._api.open_orders(symbol)
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_read(exc)
        return [r for r in rows if str(r.get("type", "")).upper() == STOP_TYPE]

    def _stop_side_and_quantity(self, stop: ExchangeStop) -> tuple[Side, Decimal]:
        """The closing side and the quantity of the whole net position the stop must cover."""
        net = self.net_position(stop.symbol)
        wanted = 1 if stop.position_side == "LONG" else -1
        if net == 0 or (net > 0) != (wanted > 0):
            raise GatewayRejectedError(
                f"no {stop.position_side} position in {stop.symbol} to protect"
            )
        closing_side: Side = "SELL" if stop.position_side == "LONG" else "BUY"
        return closing_side, abs(net)

    def _place(self, stop: ExchangeStop) -> str | None:
        closing_side, quantity = self._stop_side_and_quantity(stop)
        try:
            data = self._api.place_close_position_stop(
                stop.symbol, closing_side, stop.stop_price, quantity
            )
        except (BingXAPIError, httpx.HTTPError, TradingViolationError) as exc:
            _raise_for_write(exc)
        order_id = _order_id(_order_row(data))
        if order_id:
            self._stop_ids[stop.symbol] = order_id
        return order_id

    def _remember_stop(self, symbol: str, row: Mapping[str, Any]) -> None:
        order_id = _order_id(row)
        if order_id:
            self._stop_ids[symbol] = order_id


def _order_row(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("order"), dict):
        return dict(data["order"])
    if isinstance(data, dict):
        return dict(data)
    raise GatewayTimeoutError(f"unexpected order payload: {type(data).__name__}")


def _order_id(row: Mapping[str, Any]) -> str | None:
    value = row.get("orderID") or row.get("orderId")  # the string form first (BingX docs)
    return None if value in (None, "") else str(value)


def _replace_refusal(response: Any) -> str | None:
    """What the cancel-and-replace reply says when the exchange did not do the replace.

    The reply has code 0 even when nothing changed. Its result fields (observed on VST:
    ``cancelResult``, ``cancelMsg``, ``replaceResult``, ``replaceMsg``) say what happened. Both
    must be ``"true"``; anything else is a refusal, with the exchange's own words. A reply without
    these fields returns None and the open orders decide.
    """
    if not isinstance(response, Mapping):
        return None
    if "cancelResult" not in response and "replaceResult" not in response:
        return None
    cancel_ok = str(response.get("cancelResult", "")).lower() == "true"
    replace_ok = str(response.get("replaceResult", "")).lower() == "true"
    if cancel_ok and replace_ok:
        return None
    return (
        f"the exchange reports cancel={response.get('cancelResult')!r} "
        f"({response.get('cancelMsg') or 'no message'}), "
        f"replace={response.get('replaceResult')!r} "
        f"({response.get('replaceMsg') or 'no message'})"
    )


def _fee(row: Mapping[str, Any], executed: Decimal) -> Decimal:
    if executed == 0:
        return ZERO
    for key in ("commission", "fee"):
        if row.get(key) not in (None, ""):
            return abs(_decimal(row[key]))
    raise GatewayTimeoutError("the exchange did not report a fee for a filled order")


def _stop_from_row(symbol: str, row: Mapping[str, Any]) -> ExchangeStop:
    side = str(row.get("side", "")).upper()
    if side not in ("BUY", "SELL"):
        raise GatewayRejectedError(f"stop order with unknown side {side!r}")
    price = _decimal(row.get("stopPrice"))
    if price <= 0:
        raise GatewayRejectedError("stop order without a trigger price")
    raw_quantity = row.get("origQty")
    quantity = None if raw_quantity in (None, "") else _decimal(raw_quantity)
    return ExchangeStop(symbol, "LONG" if side == "SELL" else "SHORT", price, quantity)
