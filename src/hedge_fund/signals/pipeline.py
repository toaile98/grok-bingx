"""Signal pipeline: validate, ask the Risk Engine, hand an approved request to the Order Manager.

The pipeline never builds an order itself and never talks to an exchange. A ``BotRequest`` can only
be created from an approved Risk Engine ``Decision`` (the Order Manager enforces this again), so a
rejected or unvalidated signal has no way to become an order.

Each signal is recorded in the audit log (``system_events``, type ``signal``) with its outcome and,
when there is one, the client order id. The deterministic ``signal_id`` doubles as the idempotency
key: ids already in the log are loaded at start-up, so a restart cannot replay a decision.

Signals are handled one at a time and each one becomes its own batch. Netting across bots in the
same bar is therefore not used here, which is conservative: the Risk Engine always sees the ledger
as it is after the previous signal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from hedge_fund.backtesting.models import Side
from hedge_fund.execution.order_manager import BotRequest, OrderManager
from hedge_fund.execution.states import OrderState
from hedge_fund.portfolio.ledger import ClosedTrade, LedgerError
from hedge_fund.risk.engine import Decision, EntryProposal, ExitProposal, RiskEngine
from hedge_fund.signals.models import Signal
from hedge_fund.signals.validator import SignalValidator

Outcome = Literal[
    "ORDERED",
    "REJECTED_VALIDATION",
    "REJECTED_RISK",
    "REJECTED_ORDER",
    "DUPLICATE",
    "ERROR",
]
AUDIT_EVENT = "signal"
ID_PREFIX = "signal_id="


@dataclass(frozen=True)
class PipelineResult:
    signal_id: str
    outcome: Outcome
    reasons: tuple[str, ...] = ()
    client_order_id: str | None = None
    order_state: OrderState | None = None
    closed_trades: tuple[ClosedTrade, ...] = ()


class SignalPipeline:
    def __init__(
        self,
        *,
        validator: SignalValidator,
        risk: RiskEngine,
        manager: OrderManager,
        clock_ms: Callable[[], int],
    ) -> None:
        self._validator = validator
        self._risk = risk
        self._manager = manager
        self._clock = clock_ms
        self._seen = self._load_seen()

    def _load_seen(self) -> set[str]:
        seen: set[str] = set()
        for message in self._manager.store.system_event_messages(AUDIT_EVENT):
            head = message.split(" ", 1)[0]
            if head.startswith(ID_PREFIX):
                seen.add(head[len(ID_PREFIX) :])
        return seen

    # ------------------------------------------------------------------------------ process
    def process(self, signal: Signal, marks: Mapping[str, Decimal]) -> PipelineResult:
        signal_id = signal.signal_id
        now = self._clock()
        handled = signal_id in self._seen
        verdict = self._validator.validate(signal, now, already_handled=handled)
        if handled:
            return self._finish(signal, "DUPLICATE", verdict.reasons, now)
        if not verdict.ok:
            return self._finish(signal, "REJECTED_VALIDATION", verdict.reasons, now)
        if marks.get(signal.symbol, Decimal(0)) <= 0:
            return self._finish(
                signal, "REJECTED_VALIDATION", (f"no mark price for {signal.symbol}",), now
            )

        try:
            request, reasons = self._request_for(signal, marks, now)
        except (LedgerError, ArithmeticError, KeyError, ValueError) as exc:
            return self._finish(signal, "ERROR", (f"error before ordering: {exc}",), now)
        if request is None:
            return self._finish(signal, "REJECTED_RISK", reasons, now)

        try:
            batch = self._manager.submit_batch(signal.symbol, [request], marks)
        except Exception as exc:
            # The order state is not known here. Record it, keep the id as handled, and let the
            # caller see the failure; the Order Manager has already blocked what it could not
            # explain.
            self._finish(signal, "ERROR", (f"order submission raised {type(exc).__name__}",), now)
            raise
        outcome: Outcome = "REJECTED_ORDER" if batch.state is OrderState.REJECTED else "ORDERED"
        return self._finish(
            signal,
            outcome,
            batch.reasons,
            now,
            client_order_id=batch.client_order_id,
            order_state=batch.state,
            closed_trades=batch.closed_trades,
        )

    # ------------------------------------------------------------------------------ helpers
    def _request_for(
        self, signal: Signal, marks: Mapping[str, Decimal], now: int
    ) -> tuple[BotRequest | None, tuple[str, ...]]:
        rules = self._manager.rules.get(signal.symbol)
        if signal.action == "exit":
            decision = self._risk.evaluate_exit(ExitProposal(signal.bot_id, signal.symbol))
            if not decision.approved:
                return None, self._reasons(decision)
            position = self._manager.ledger.account(signal.bot_id).positions[signal.symbol]
            signed = -decision.quantity if position.side == "LONG" else decision.quantity
            return BotRequest(signal.bot_id, signal.symbol, signed, "EXIT", decision), ()

        side: Side = "LONG" if signal.action == "enter_long" else "SHORT"
        proposal = EntryProposal(
            signal.bot_id, signal.symbol, side, signal.reference_price, signal.stop_price, now
        )
        decision = self._risk.evaluate_entry(proposal, rules, marks)
        if not decision.approved:
            return None, self._reasons(decision)
        signed = decision.quantity if side == "LONG" else -decision.quantity
        request = BotRequest(
            signal.bot_id, signal.symbol, signed, "ENTRY", decision, signal.stop_price
        )
        return request, ()

    @staticmethod
    def _reasons(decision: Decision) -> tuple[str, ...]:
        return tuple(decision.reasons) or ("rejected by the Risk Engine",)

    def _finish(
        self,
        signal: Signal,
        outcome: Outcome,
        reasons: tuple[str, ...],
        now: int,
        *,
        client_order_id: str | None = None,
        order_state: OrderState | None = None,
        closed_trades: tuple[ClosedTrade, ...] = (),
    ) -> PipelineResult:
        signal_id = signal.signal_id
        text = "; ".join(reasons) if reasons else "-"
        message = f"{ID_PREFIX}{signal_id} outcome={outcome} order={client_order_id or '-'} {text}"
        self._manager.store.system_event(AUDIT_EVENT, message, now)
        if outcome != "DUPLICATE":
            self._seen.add(signal_id)
        return PipelineResult(
            signal_id, outcome, reasons, client_order_id, order_state, closed_trades
        )
