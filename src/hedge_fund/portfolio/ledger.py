"""Virtual accounts and positions (docs/account_model.md sections 1 and 2).

The ledger is pure bookkeeping. It does not decide anything: policy (no pyramiding, exposure caps,
kill switch) lives in the Risk Engine. The ledger refuses only what would corrupt the books:
a fill that flips a position, a missing stop at open, a widened stop, a missing mark price.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from hedge_fund.backtesting.models import Side

ZERO = Decimal(0)


class LedgerError(ValueError):
    """The requested operation would corrupt the books. Never swallowed silently."""


@dataclass
class VirtualPosition:
    strategy_id: str
    symbol: str
    side: Side
    quantity: Decimal
    entry_price: Decimal
    stop_price: Decimal
    opened_ms: int
    risk_budget: Decimal
    fees_paid: Decimal = ZERO
    funding_paid: Decimal = ZERO  # positive = cost

    @property
    def sign(self) -> int:
        return 1 if self.side == "LONG" else -1

    @property
    def signed_quantity(self) -> Decimal:
        return self.quantity * self.sign

    def notional(self, mark: Decimal) -> Decimal:
        return self.quantity * mark

    def unrealized(self, mark: Decimal) -> Decimal:
        return (mark - self.entry_price) * self.signed_quantity


@dataclass(frozen=True)
class ClosedTrade:
    """A full or partial close. Fees and funding are the share that belongs to the closed part."""

    strategy_id: str
    symbol: str
    side: Side
    quantity: Decimal
    entry_price: Decimal
    exit_price: Decimal
    opened_ms: int
    closed_ms: int
    gross_pnl: Decimal
    fees: Decimal
    funding: Decimal
    risk_budget: Decimal  # the share of the entry risk budget that belongs to the closed part
    reason: str

    @property
    def net_pnl(self) -> Decimal:
        return self.gross_pnl - self.fees - self.funding


@dataclass
class VirtualAccount:
    strategy_id: str
    initial_equity: Decimal
    realized_pnl: Decimal = ZERO
    fees_paid: Decimal = ZERO
    funding_paid: Decimal = ZERO  # positive = cost
    positions: dict[str, VirtualPosition] = field(default_factory=dict)

    def unrealized(self, marks: Mapping[str, Decimal]) -> Decimal:
        total = ZERO
        for symbol, position in self.positions.items():
            total += position.unrealized(_mark(marks, symbol))
        return total

    def equity(self, marks: Mapping[str, Decimal]) -> Decimal:
        return (
            self.initial_equity
            + self.realized_pnl
            - self.fees_paid
            - self.funding_paid
            + self.unrealized(marks)
        )

    def gross_notional(self, marks: Mapping[str, Decimal]) -> Decimal:
        total = ZERO
        for symbol, position in self.positions.items():
            total += position.notional(_mark(marks, symbol))
        return total


def _mark(marks: Mapping[str, Decimal], symbol: str) -> Decimal:
    mark = marks.get(symbol)
    if mark is None or mark <= 0:
        raise LedgerError(f"no valid mark price for {symbol}")
    return mark


class PortfolioLedger:
    def __init__(self, initial_equity: Mapping[str, Decimal]) -> None:
        if not initial_equity:
            raise LedgerError("at least one virtual account is required")
        if any(v <= 0 for v in initial_equity.values()):
            raise LedgerError("initial equity must be positive for every account")
        self.accounts: dict[str, VirtualAccount] = {
            sid: VirtualAccount(sid, eq) for sid, eq in sorted(initial_equity.items())
        }

    # ----------------------------------------------------------------------------- queries
    def account(self, strategy_id: str) -> VirtualAccount:
        try:
            return self.accounts[strategy_id]
        except KeyError:
            raise LedgerError(f"unknown virtual account {strategy_id}") from None

    def positions_in(self, symbol: str) -> list[VirtualPosition]:
        return [a.positions[symbol] for a in self.accounts.values() if symbol in a.positions]

    def net_quantity(self, symbol: str) -> Decimal:
        return sum((p.signed_quantity for p in self.positions_in(symbol)), ZERO)

    def equity(self, marks: Mapping[str, Decimal]) -> Decimal:
        return sum((a.equity(marks) for a in self.accounts.values()), ZERO)

    def gross_notional(self, marks: Mapping[str, Decimal]) -> Decimal:
        return sum((a.gross_notional(marks) for a in self.accounts.values()), ZERO)

    def net_signed_notional(self, marks: Mapping[str, Decimal]) -> Decimal:
        total = ZERO
        for account in self.accounts.values():
            for symbol, position in account.positions.items():
                total += position.signed_quantity * _mark(marks, symbol)
        return total

    def symbol_gross_notional(self, symbol: str, marks: Mapping[str, Decimal]) -> Decimal:
        positions = self.positions_in(symbol)
        if not positions:
            return ZERO
        mark = _mark(marks, symbol)
        return sum((p.quantity * mark for p in positions), ZERO)

    # ----------------------------------------------------------------------------- changes
    def apply_fill(
        self,
        strategy_id: str,
        symbol: str,
        signed_quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        time_ms: int,
        *,
        stop_price: Decimal | None = None,
        risk_budget: Decimal | None = None,
        reason: str = "signal",
    ) -> ClosedTrade | None:
        """Apply one fill to one bot. Returns a ClosedTrade when the fill reduces a position."""
        if signed_quantity == 0:
            raise LedgerError("fill quantity is zero")
        if price <= 0:
            raise LedgerError("fill price must be positive")
        if fee < 0:
            raise LedgerError("fee cannot be negative")
        account = self.account(strategy_id)
        position = account.positions.get(symbol)
        side: Side = "LONG" if signed_quantity > 0 else "SHORT"

        if position is None:
            self._open(
                account,
                symbol,
                side,
                abs(signed_quantity),
                price,
                fee,
                time_ms,
                stop_price,
                risk_budget,
            )
            return None
        if position.side == side:
            self._increase(account, position, abs(signed_quantity), price, fee, risk_budget)
            return None
        return self._reduce(account, position, abs(signed_quantity), price, fee, time_ms, reason)

    def _open(
        self,
        account: VirtualAccount,
        symbol: str,
        side: Side,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        time_ms: int,
        stop_price: Decimal | None,
        risk_budget: Decimal | None,
    ) -> None:
        if stop_price is None or risk_budget is None or risk_budget <= 0:
            raise LedgerError("opening a position requires a stop and a positive risk budget")
        if side == "LONG" and not stop_price < price:
            raise LedgerError("long stop must be below the fill price")
        if side == "SHORT" and not stop_price > price:
            raise LedgerError("short stop must be above the fill price")
        account.positions[symbol] = VirtualPosition(
            strategy_id=account.strategy_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=price,
            stop_price=stop_price,
            opened_ms=time_ms,
            risk_budget=risk_budget,
            fees_paid=fee,
        )
        account.fees_paid += fee

    @staticmethod
    def _increase(
        account: VirtualAccount,
        position: VirtualPosition,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        risk_budget: Decimal | None,
    ) -> None:
        """Same-side fill: a further (partial) fill of the same entry. Average the price.

        ``risk_budget`` is the share of the entry's budget that belongs to this fill; shares add up
        to the full budget when the entry is fully filled.
        """
        total = position.quantity + quantity
        position.entry_price = (position.entry_price * position.quantity + price * quantity) / total
        position.quantity = total
        position.fees_paid += fee
        account.fees_paid += fee
        if risk_budget is not None:
            position.risk_budget += risk_budget

    @staticmethod
    def _reduce(
        account: VirtualAccount,
        position: VirtualPosition,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        time_ms: int,
        reason: str,
    ) -> ClosedTrade:
        if quantity > position.quantity:
            raise LedgerError("a fill cannot reduce more than the bot's own position")
        share = quantity / position.quantity
        trade_fees = position.fees_paid * share + fee
        trade_funding = position.funding_paid * share
        trade_budget = position.risk_budget * share
        gross = (price - position.entry_price) * quantity * position.sign
        trade = ClosedTrade(
            strategy_id=position.strategy_id,
            symbol=position.symbol,
            side=position.side,
            quantity=quantity,
            entry_price=position.entry_price,
            exit_price=price,
            opened_ms=position.opened_ms,
            closed_ms=time_ms,
            gross_pnl=gross,
            fees=trade_fees,
            funding=trade_funding,
            risk_budget=trade_budget,
            reason=reason,
        )
        account.realized_pnl += gross
        account.fees_paid += fee
        if quantity == position.quantity:
            del account.positions[position.symbol]
        else:
            position.quantity -= quantity
            position.fees_paid -= position.fees_paid * share
            position.funding_paid -= trade_funding
            position.risk_budget -= trade_budget
        return trade

    def apply_funding(self, symbol: str, rate: Decimal, mark_price: Decimal) -> Decimal:
        """Each bot pays on its own signed quantity. Returns the total paid (positive = cost).

        Funding is linear in signed quantity, so the total equals the exchange charge on the net
        position exactly (docs/account_model.md section 3).
        """
        if mark_price <= 0:
            raise LedgerError("funding mark price must be positive")
        total = ZERO
        for position in self.positions_in(symbol):
            payment = rate * mark_price * position.signed_quantity
            position.funding_paid += payment
            self.accounts[position.strategy_id].funding_paid += payment
            total += payment
        return total

    def move_stop(self, strategy_id: str, symbol: str, new_stop: Decimal) -> None:
        """Tighten a virtual stop. Widening is refused (allow_widening_stop: false)."""
        position = self.account(strategy_id).positions.get(symbol)
        if position is None:
            raise LedgerError("no position to move a stop on")
        if position.side == "LONG":
            if new_stop < position.stop_price:
                raise LedgerError("a stop cannot be widened")
        elif new_stop > position.stop_price:
            raise LedgerError("a stop cannot be widened")
        position.stop_price = new_stop
