"""Position sizing from a risk budget (plan section 6.1).

Pure functions, shared by the backtest and the future order path.

    risk_budget     = account_equity * risk_per_trade
    price_risk      = |entry - stop|
    cost_per_unit   = entry * (2 * taker_fee + slippage)     # entry + exit fee, adverse slippage
    quantity        = risk_budget / (price_risk + cost_per_unit), rounded DOWN to the lot step

Then the result is checked against minimum order size and leverage. If a minimum order would
push the realized loss above the budget, the trade is rejected (plan 6.1), never oversized.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import InstrumentRules, Side


@dataclass(frozen=True)
class SizingResult:
    accepted: bool
    quantity: Decimal
    notional: Decimal
    leverage: Decimal
    worst_case_loss: Decimal  # price risk + costs, times quantity, in account currency
    reason: str


def size_position(
    *,
    side: Side,
    account_equity: Decimal,
    entry_price: Decimal,
    stop_price: Decimal,
    risk_per_trade: Decimal,
    max_loss_multiple: Decimal,
    max_leverage: Decimal,
    slippage_rate: Decimal,
    rules: InstrumentRules,
) -> SizingResult:
    def reject(reason: str) -> SizingResult:
        zero = Decimal(0)
        return SizingResult(False, zero, zero, zero, zero, reason)

    if account_equity <= 0:
        return reject("non-positive account equity")
    if entry_price <= 0 or stop_price <= 0:
        return reject("non-positive price")
    if side == "LONG" and not stop_price < entry_price:
        return reject("long stop must be below entry")
    if side == "SHORT" and not stop_price > entry_price:
        return reject("short stop must be above entry")

    risk_budget = account_equity * risk_per_trade
    price_risk = abs(entry_price - stop_price)
    cost_per_unit = entry_price * (2 * rules.taker_fee_rate + slippage_rate)
    raw_qty = risk_budget / (price_risk + cost_per_unit)
    qty = rules.round_down_quantity(raw_qty)

    # Leverage cap: notional may not exceed max_leverage * equity.
    max_qty_by_leverage = rules.round_down_quantity(max_leverage * account_equity / entry_price)
    if qty > max_qty_by_leverage:
        qty = max_qty_by_leverage

    if qty < rules.min_quantity:
        return reject(f"quantity {qty} below minimum {rules.min_quantity}")
    notional = qty * entry_price
    if notional < rules.min_notional_usdt:
        return reject(f"notional {notional} below minimum {rules.min_notional_usdt}")

    worst_case_loss = qty * (price_risk + cost_per_unit)
    if worst_case_loss > risk_budget * max_loss_multiple:
        return reject("worst-case loss exceeds max-loss cap")

    return SizingResult(
        accepted=True,
        quantity=qty,
        notional=notional,
        leverage=notional / account_equity,
        worst_case_loss=worst_case_loss,
        reason="ok",
    )
