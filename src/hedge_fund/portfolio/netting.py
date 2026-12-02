"""Internal netting, fill allocation and the exchange stop on the net position.

Rules are in docs/account_model.md sections 3 and 4. Everything here is a pure function over
decimals and the ledger, so the Order Manager (Sprint 7) can call it and tests can check it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class NettingPlan:
    cross_quantity: Decimal
    external_quantity: Decimal  # absolute size of the order that must reach the exchange
    external_sign: int  # +1 buy, -1 sell, 0 = nothing to send
    crossed: dict[str, Decimal]  # signed quantity each bot receives internally
    external_capacity: dict[str, Decimal]  # absolute quantity each bot still expects externally


def plan_netting(requests: Mapping[str, Decimal], quantity_step: Decimal) -> NettingPlan:
    """Split signed bot requests into an internal cross and an external order (section 3)."""
    if quantity_step <= 0:
        raise ValueError("quantity step must be positive")
    buys = {k: v for k, v in requests.items() if v > 0}
    sells = {k: -v for k, v in requests.items() if v < 0}
    buy_total = sum(buys.values(), ZERO)
    sell_total = sum(sells.values(), ZERO)
    cross = min(buy_total, sell_total)
    buy_side_larger = buy_total >= sell_total
    larger, smaller = (buys, sells) if buy_side_larger else (sells, buys)
    sign = 1 if buy_side_larger else -1
    crossed_larger = _split(cross, larger, quantity_step)
    crossed: dict[str, Decimal] = {k: -sign * v for k, v in smaller.items()}
    for key, quantity in crossed_larger.items():
        if quantity != 0:
            crossed[key] = sign * quantity
    capacity = {k: larger[k] - crossed_larger[k] for k in larger}
    external = sum(capacity.values(), ZERO)
    return NettingPlan(
        cross_quantity=cross,
        external_quantity=external,
        external_sign=sign if external > 0 else 0,
        crossed=crossed,
        external_capacity=capacity,
    )


def internal_allocations(
    plan: NettingPlan,
    *,
    reference_price: Decimal,
    slippage_rate: Decimal,
    taker_fee_rate: Decimal,
) -> list[FillAllocation]:
    """Internal fills: reference price, adverse slippage for both sides, normal taker fee."""
    if reference_price <= 0 or slippage_rate < 0 or taker_fee_rate < 0:
        raise ValueError("invalid pricing inputs")
    allocations: list[FillAllocation] = []
    for strategy_id in sorted(plan.crossed):
        quantity = plan.crossed[strategy_id]
        if quantity == 0:
            continue
        price = reference_price * (1 + slippage_rate if quantity > 0 else 1 - slippage_rate)
        fee = abs(quantity) * price * taker_fee_rate
        allocations.append(FillAllocation(strategy_id, quantity, price, fee, True))
    return allocations


def split_amount(total: Decimal, weights: Mapping[str, Decimal]) -> dict[str, Decimal]:
    """Split a money amount in proportion to ``weights``; parts add up to ``total`` exactly."""
    return _split(total, weights, None)


def allocate_increment(
    capacity: Mapping[str, Decimal], increment: Decimal, quantity_step: Decimal
) -> dict[str, Decimal]:
    """Split a NEW exchange fill across bots by remaining capacity.

    Unlike a cumulative split this can never take quantity back from a bot: each call only adds,
    and no bot receives more than its remaining capacity. Parts add up to ``increment`` exactly.
    """
    total = sum(capacity.values(), ZERO)
    if increment < 0 or increment > total:
        raise ValueError("increment is outside the remaining capacity")
    if quantity_step <= 0:
        raise ValueError("quantity step must be positive")
    parts = {
        key: ((increment * cap / total) / quantity_step).to_integral_value(ROUND_FLOOR)
        * quantity_step
        if total > 0
        else ZERO
        for key, cap in capacity.items()
    }
    remainder = increment - sum(parts.values(), ZERO)
    order = sorted(capacity, key=lambda k: (-(capacity[k] - parts[k]), k))
    while remainder > 0:
        progressed = False
        for key in order:
            give = min(quantity_step, remainder, capacity[key] - parts[key])
            if give > 0:
                parts[key] += give
                remainder -= give
                progressed = True
            if remainder <= 0:
                break
        if not progressed:
            raise ValueError("cannot allocate the increment within capacities")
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
    plan = plan_netting(requests, quantity_step)
    larger_sign = plan.external_sign or 1
    external_total = plan.external_quantity
    if not ZERO <= external_filled <= external_total:
        raise ValueError("external fill is outside the requested net quantity")
    if external_filled > 0 and external_avg_price <= 0:
        raise ValueError("external fill needs a positive price")
    if external_filled == 0 and exchange_fee != 0:
        raise ValueError("an exchange fee without an external fill")

    external_alloc = _split(external_filled, plan.external_capacity, quantity_step)
    fee_alloc = _split(exchange_fee, external_alloc, None)
    allocations = internal_allocations(
        plan,
        reference_price=reference_price,
        slippage_rate=slippage_rate,
        taker_fee_rate=taker_fee_rate,
    )
    for strategy_id in sorted(external_alloc):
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
    cross = plan.cross_quantity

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
    """The one exchange stop of a symbol.

    ``quantity`` is the size the stop covers. It is NOT part of equality (a stop is "the same
    stop" when symbol, side and price match), but ``plan_stop_update`` compares it when both
    sides know it: on BingX VST a ``closePosition`` stop keeps the quantity it was placed with and
    does not follow a position that grows (observed 2026-12-02, docs/evidence/e2e_run1_*.json).
    """

    symbol: str
    position_side: Side  # side of the NET position the stop protects
    stop_price: Decimal
    quantity: Decimal | None = field(default=None, compare=False)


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
    price = min(stops) if side == "LONG" else max(stops)
    return ExchangeStop(symbol, side, price, abs(net))


def plan_stop_update(
    symbol: str, current: ExchangeStop | None, target: ExchangeStop | None
) -> StopAction:
    """What the Order Manager must do.

    REPLACE means: move the stop in one step (the gateway's ``replace_stop``). A second stop beside
    the first may be refused by the exchange, so "place the new one, then cancel the old" is out.
    A stop at the right price that covers the wrong quantity (the position grew or shrank since it
    was placed) is replaced too: the exchange does not resize it by itself.
    """
    if (
        current is not None
        and target is not None
        and current == target
        and current.quantity is not None
        and target.quantity is not None
        and current.quantity != target.quantity
    ):
        return StopAction("REPLACE", symbol, current, target)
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
