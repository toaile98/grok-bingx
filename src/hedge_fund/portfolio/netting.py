"""Internal netting, fill allocation and the exchange stop on the net position.

Rules are in docs/account_model.md sections 3 and 4. Everything here is a pure function over
decimals and the ledger, so the Order Manager (Sprint 7) can call it and tests can check it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from typing import Literal

from hedge_fund.backtesting.models import Side
from hedge_fund.portfolio.ledger import ClosedTrade, LedgerError, PortfolioLedger

ZERO = Decimal(0)


# --------------------------------------------------------------------------- fill allocation
@dataclass(frozen=True)
class FillAllocation:
    strategy_id: str
    signed_quantity: Decimal
    price: Decimal
    fee: Decimal
    internal: bool  # True = crossed against another bot, never sent to the exchange


@dataclass(frozen=True)
class NetAllocation:
    allocations: tuple[FillAllocation, ...]
    cross_quantity: Decimal
    external_quantity: Decimal  # requested net quantity, absolute
    external_filled: Decimal
    system_residual: Decimal  # Sum(bot cash) + residual = exchange cash (account_model section 3)


def _split(
    total: Decimal, weights: Mapping[str, Decimal], step: Decimal | None
) -> dict[str, Decimal]:
    """Proportional split. Rounds down to ``step`` (if given); the remainder goes to the largest
    weight, ties broken by the lowest strategy id, so the parts always add up to ``total``."""
    weight_sum = sum(weights.values(), ZERO)
    if total == 0 or weight_sum == 0:
        return {k: ZERO for k in weights}
    parts: dict[str, Decimal] = {}
    for key, weight in weights.items():
        raw = total * weight / weight_sum
        parts[key] = raw if step is None else (raw / step).to_integral_value(ROUND_FLOOR) * step
    remainder = total - sum(parts.values(), ZERO)
    if remainder != 0:
        target = max(sorted(weights), key=lambda k: weights[k])
        parts[target] += remainder
    return parts


def allocate_net_fill(
    requests: Mapping[str, Decimal],
    *,
    external_filled: Decimal,
    external_avg_price: Decimal,
    exchange_fee: Decimal,
    reference_price: Decimal,
    slippage_rate: Decimal,
    taker_fee_rate: Decimal,
    quantity_step: Decimal,
) -> NetAllocation:
    """Allocate the result of netting one symbol across bots.

    ``requests`` are signed quantities per bot (positive = buy). ``external_filled`` is the
    CUMULATIVE exchange fill of the net delta (absolute quantity), so calling again after a further
    partial fill returns the new cumulative allocation; the caller applies the difference.
    """
    if reference_price <= 0 or quantity_step <= 0 or slippage_rate < 0 or taker_fee_rate < 0:
        raise ValueError("invalid pricing inputs")
    buys = {k: v for k, v in requests.items() if v > 0}
    sells = {k: -v for k, v in requests.items() if v < 0}
    buy_total = sum(buys.values(), ZERO)
    sell_total = sum(sells.values(), ZERO)
    cross = min(buy_total, sell_total)
    larger, smaller = (buys, sells) if buy_total >= sell_total else (sells, buys)
    larger_sign = 1 if buy_total >= sell_total else -1
    larger_total = sum(larger.values(), ZERO)
    external_total = larger_total - cross

    if not ZERO <= external_filled <= external_total:
        raise ValueError("external fill is outside the requested net quantity")
    if external_filled > 0 and external_avg_price <= 0:
        raise ValueError("external fill needs a positive price")
    if external_filled == 0 and exchange_fee != 0:
        raise ValueError("an exchange fee without an external fill")

    buy_price = reference_price * (1 + slippage_rate)
    sell_price = reference_price * (1 - slippage_rate)
    crossed_larger = _split(cross, larger, quantity_step)
    external_weights = {k: larger[k] - crossed_larger[k] for k in larger}
    external_alloc = _split(external_filled, external_weights, quantity_step)
    fee_alloc = _split(exchange_fee, external_alloc, None)

    allocations: list[FillAllocation] = []

    def internal(strategy_id: str, quantity: Decimal, sign: int) -> None:
        if quantity == 0:
            return
        price = buy_price if sign > 0 else sell_price
        allocations.append(
            FillAllocation(
                strategy_id, quantity * sign, price, quantity * price * taker_fee_rate, True
            )
        )

    for strategy_id in sorted(smaller):
        internal(strategy_id, smaller[strategy_id], -larger_sign)
    for strategy_id in sorted(larger):
        internal(strategy_id, crossed_larger[strategy_id], larger_sign)
        quantity = external_alloc[strategy_id]
        if quantity != 0:
            allocations.append(
                FillAllocation(
                    strategy_id,
                    quantity * larger_sign,
                    external_avg_price,
                    fee_alloc[strategy_id],
                    False,
                )
            )

    bot_cash = sum((-a.signed_quantity * a.price - a.fee for a in allocations), ZERO)
    exchange_cash = -(external_filled * larger_sign) * external_avg_price - exchange_fee
    if external_filled == 0:
        exchange_cash = ZERO
    return NetAllocation(
        allocations=tuple(allocations),
        cross_quantity=cross,
        external_quantity=external_total,
        external_filled=external_filled,
        system_residual=exchange_cash - bot_cash,
    )


# --------------------------------------------------------------------- exchange stop (D-3)
@dataclass(frozen=True)
class ExchangeStop:
    symbol: str
    position_side: Side  # side of the NET position the stop protects
    stop_price: Decimal


StopActionKind = Literal["NONE", "PLACE", "REPLACE", "CANCEL"]


@dataclass(frozen=True)
class StopAction:
    kind: StopActionKind
    symbol: str
    current: ExchangeStop | None
    target: ExchangeStop | None


def target_exchange_stop(ledger: PortfolioLedger, symbol: str) -> ExchangeStop | None:
    """Widest virtual stop among the bots holding the net side (account_model section 4)."""
    net = ledger.net_quantity(symbol)
    if net == 0:
        return None
    side: Side = "LONG" if net > 0 else "SHORT"
    stops = [p.stop_price for p in ledger.positions_in(symbol) if p.side == side]
    if not stops:  # net is non-zero so some bot holds that side; guard anyway
        raise LedgerError(f"net position in {symbol} without a bot on the net side")
    return ExchangeStop(symbol, side, min(stops) if side == "LONG" else max(stops))


def plan_stop_update(
    symbol: str, current: ExchangeStop | None, target: ExchangeStop | None
) -> StopAction:
    """What the Order Manager must do.

    REPLACE means: place the new stop first, then cancel the old one.
    """
    if current == target:
        kind: StopActionKind = "NONE"
    elif target is None:
        kind = "CANCEL"
    elif current is None:
        kind = "PLACE"
    else:
        kind = "REPLACE"
    return StopAction(kind, symbol, current, target)


def allocate_exchange_stop_trigger(
    ledger: PortfolioLedger,
    symbol: str,
    fill_price: Decimal,
    exchange_fee: Decimal,
    time_ms: int,
) -> list[ClosedTrade]:
    """The exchange stop filled, so the exchange is flat: close every virtual position in the symbol
    at the fill price, fee in proportion to quantity (account_model section 4)."""
    positions = sorted(ledger.positions_in(symbol), key=lambda p: p.strategy_id)
    if not positions:
        return []
    weights = {p.strategy_id: p.quantity for p in positions}
    fees = _split(exchange_fee, weights, None)
    trades: list[ClosedTrade] = []
    for position in positions:
        trade = ledger.apply_fill(
            position.strategy_id,
            symbol,
            -position.signed_quantity,
            fill_price,
            fees[position.strategy_id],
            time_ms,
            reason="exchange_stop",
        )
        if trade is not None:
            trades.append(trade)
    return trades


def reconciles(ledger: PortfolioLedger, symbol: str, exchange_net_quantity: Decimal) -> bool:
    """True when the exchange position equals the signed sum of virtual positions."""
    return ledger.net_quantity(symbol) == exchange_net_quantity
