"""Risk Engine: approves or rejects every order proposal (plan section 6, docs/account_model.md 5).

Fail closed: a missing input, an unknown state or an unexpected error is a rejection. Every decision
lists every check it ran, so the audit log can show why.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import InstrumentRules, Side
from hedge_fund.config.models import RiskParams
from hedge_fund.portfolio.ledger import LedgerError, PortfolioLedger
from hedge_fund.risk.position_sizing import size_position
from hedge_fund.risk.state import RiskState

ZERO = Decimal(0)


@dataclass(frozen=True)
class EntryProposal:
    strategy_id: str
    symbol: str
    side: Side
    reference_price: Decimal
    stop_price: Decimal | None
    time_ms: int


@dataclass(frozen=True)
class ExitProposal:
    strategy_id: str
    symbol: str
    quantity: Decimal | None = None  # None = the bot's whole position


@dataclass(frozen=True)
class RiskCheck:
    name: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class Decision:
    approved: bool
    quantity: Decimal
    notional: Decimal
    leverage: Decimal
    worst_case_loss: Decimal
    risk_budget: Decimal
    checks: tuple[RiskCheck, ...]

    @property
    def reasons(self) -> list[str]:
        return [c.detail or c.name for c in self.checks if not c.passed]


def _rejected(checks: list[RiskCheck]) -> Decision:
    return Decision(False, ZERO, ZERO, ZERO, ZERO, ZERO, tuple(checks))


class RiskEngine:
    def __init__(
        self,
        params: RiskParams,
        ledger: PortfolioLedger,
        state: RiskState,
        *,
        slippage_rate: Decimal,
    ) -> None:
        self.params = params
        self.ledger = ledger
        self.state = state
        self.slippage_rate = slippage_rate

    # ----------------------------------------------------------------------------- entries
    def evaluate_entry(
        self,
        proposal: EntryProposal,
        rules: InstrumentRules | None,
        marks: Mapping[str, Decimal],
    ) -> Decision:
        try:
            return self._evaluate_entry(proposal, rules, marks)
        except (LedgerError, ArithmeticError, KeyError, ValueError) as exc:
            return _rejected([RiskCheck("engine_error", False, f"risk engine error: {exc}")])

    def _evaluate_entry(
        self,
        proposal: EntryProposal,
        rules: InstrumentRules | None,
        marks_in: Mapping[str, Decimal],
    ) -> Decision:
        p = self.params
        state = self.state
        ledger = self.ledger
        checks: list[RiskCheck] = []

        def add(name: str, passed: bool, detail: str = "") -> None:
            checks.append(RiskCheck(name, passed, detail))

        marks = dict(marks_in)
        if proposal.reference_price > 0:
            marks.setdefault(proposal.symbol, proposal.reference_price)
        state.update(proposal.time_ms, ledger, marks)

        account = ledger.accounts.get(proposal.strategy_id)
        add("known_bot", account is not None, f"unknown bot {proposal.strategy_id}")
        add("kill_switch_off", not state.kill_switch_active, state.kill_switch_reason)
        add("exchange_state_known", state.exchange_state_known, "exchange state is unknown")
        add(
            "bot_not_paused",
            proposal.strategy_id not in state.paused,
            state.paused.get(proposal.strategy_id, ""),
        )
        add("daily_loss_halt_off", not state.daily_halt_active, "daily loss limit reached")

        add("reference_price_positive", proposal.reference_price > 0, "non-positive price")
        stop = proposal.stop_price
        add("stop_present", stop is not None, "an entry without a stop is not allowed")
        if stop is not None and proposal.reference_price > 0:
            on_loss_side = (
                stop < proposal.reference_price
                if proposal.side == "LONG"
                else stop > proposal.reference_price
            )
            add("stop_on_loss_side", on_loss_side, "stop is not on the loss side of the entry")
        add(
            "instrument_rules",
            rules is not None and rules.symbol == proposal.symbol,
            "instrument rules unavailable",
        )

        if account is not None:
            add(
                "max_positions_per_bot",
                len(account.positions) < p.max_positions_per_bot,
                f"bot already holds {len(account.positions)} positions",
            )
            add(
                "no_pyramiding",
                proposal.symbol not in account.positions,
                f"bot already holds {proposal.symbol}; adding to a position is not allowed",
            )
        if account is None or rules is None or stop is None or not all(c.passed for c in checks):
            return _rejected(checks)

        # -------------------------------------------------------------------------- sizing
        bot_equity = account.equity(marks)
        sizing = size_position(
            side=proposal.side,
            account_equity=bot_equity,
            entry_price=proposal.reference_price,
            stop_price=stop,
            risk_per_trade=p.risk_per_trade,
            max_loss_multiple=p.max_loss_multiple,
            max_leverage=p.max_leverage,
            slippage_rate=self.slippage_rate,
            rules=rules,
        )
        add("sizing", sizing.accepted, sizing.reason)
        if not sizing.accepted:
            return _rejected(checks)

        # ---------------------------------------------------- leverage and portfolio room
        limits = p.portfolio
        price = proposal.reference_price
        portfolio_equity = ledger.equity(marks)
        net = ledger.net_signed_notional(marks)
        rooms = {
            "bot leverage": p.max_leverage * bot_equity - account.gross_notional(marks),
            "portfolio gross": limits.max_gross_exposure * portfolio_equity
            - ledger.gross_notional(marks),
            "symbol concentration": limits.max_symbol_concentration * portfolio_equity
            - ledger.symbol_gross_notional(proposal.symbol, marks),
            "portfolio net": limits.max_net_exposure * portfolio_equity
            - (net if proposal.side == "LONG" else -net),
        }
        binding = min(rooms, key=lambda name: rooms[name])
        cap_quantity = rules.round_down_quantity(max(rooms[binding], ZERO) / price)
        quantity = min(sizing.quantity, cap_quantity)
        reduced = quantity < sizing.quantity
        notional = quantity * price
        fits = quantity >= rules.min_quantity and notional >= rules.min_notional_usdt
        if reduced and fits:
            add(
                "exposure_caps",
                True,
                f"quantity reduced from {sizing.quantity} to {quantity} by {binding}",
            )
        else:
            add(
                "exposure_caps",
                fits,
                f"{binding} leaves no room for a minimum order (room {rooms[binding]:.2f})",
            )
        if not fits:
            return _rejected(checks)

        scale = quantity / sizing.quantity
        return Decision(
            approved=True,
            quantity=quantity,
            notional=notional,
            leverage=notional / bot_equity,
            worst_case_loss=sizing.worst_case_loss * scale,
            risk_budget=bot_equity * p.risk_per_trade * scale,
            checks=tuple(checks),
        )

    # ------------------------------------------------------------------------------- exits
    def evaluate_exit(self, proposal: ExitProposal) -> Decision:
        """Reduce-only. Never blocked by the kill switch, a pause or a halt: closing cuts risk."""
        checks: list[RiskCheck] = []
        account = self.ledger.accounts.get(proposal.strategy_id)
        position = None if account is None else account.positions.get(proposal.symbol)
        checks.append(
            RiskCheck("has_position", position is not None, "the bot holds no such position")
        )
        if position is None:
            return _rejected(checks)
        quantity = position.quantity if proposal.quantity is None else proposal.quantity
        checks.append(
            RiskCheck(
                "reduce_only",
                0 < quantity <= position.quantity,
                "an exit must be positive and not above the bot's own position",
            )
        )
        if not checks[-1].passed:
            return _rejected(checks)
        return Decision(True, quantity, ZERO, ZERO, ZERO, ZERO, tuple(checks))
