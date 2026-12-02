"""Kill switch workflow (plan section 6.4). A stateful safety workflow, not a process kill.

When it fires (``RiskState`` turned it on from a drawdown, or an operator called ``trigger``):
 1. entries are blocked at once (the flag itself: the Risk Engine and the Order Manager refuse);
 2. opening orders that are still working are cancelled;
 3. every protective stop is verified and re-placed if it is missing or wrong;
 4. the books are reconciled with the exchange;
 5. the operator is alerted;
 6. nothing resumes by itself: ``resume`` needs a named operator, a reason, and a clean
    reconciliation with every position protected.

Policy for existing positions (BUILD_PLAN open decision, proposal accepted as the only one built):
``HOLD_AND_PROTECT`` keeps positions open and keeps their exchange stops; exits stay allowed
(closing cuts risk). Flattening automatically is NOT implemented, on purpose: a market order sent
by a safety mechanism needs its own tested design and an explicit decision.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from hedge_fund.execution.order_manager import OrderManager
from hedge_fund.execution.states import OrderState
from hedge_fund.monitoring.alerts import AlertDispatcher
from hedge_fund.portfolio.ledger import LedgerError

CANCELLABLE = (OrderState.ACKNOWLEDGED, OrderState.PARTIALLY_FILLED)


class KillSwitchPolicy(StrEnum):
    HOLD_AND_PROTECT = "HOLD_AND_PROTECT"


class ResumeRefusedError(RuntimeError):
    """The kill switch cannot be lifted yet. The message says why."""


@dataclass
class KillSwitchReport:
    reason: str
    entries_blocked: bool = False
    cancelled_orders: list[str] = field(default_factory=list)
    stops_ok: dict[str, bool] = field(default_factory=dict)
    reconciled: bool = False
    differences: dict[str, str] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return (
            self.entries_blocked
            and self.reconciled
            and all(self.stops_ok.values())
            and not self.differences
        )

    def summary(self) -> str:
        stops = ", ".join(f"{s}={'ok' if ok else 'MISSING'}" for s, ok in self.stops_ok.items())
        parts = [
            f"entries blocked: {self.entries_blocked}",
            f"cancelled orders: {len(self.cancelled_orders)}",
            f"stops: {stops or 'no positions'}",
            f"reconciled: {self.reconciled}",
        ]
        if self.differences:
            parts.append(
                "differences: " + "; ".join(f"{s}: {d}" for s, d in self.differences.items())
            )
        return " | ".join(parts)


class KillSwitchController:
    def __init__(
        self,
        manager: OrderManager,
        alerts: AlertDispatcher,
        clock_ms: Callable[[], int],
        marks: Callable[[], Mapping[str, Decimal]],
        *,
        policy: KillSwitchPolicy = KillSwitchPolicy.HOLD_AND_PROTECT,
    ) -> None:
        self._manager = manager
        self._alerts = alerts
        self._clock = clock_ms
        self._marks = marks
        self.policy = policy
        self._handled_reason: str | None = None
        self.last_report: KillSwitchReport | None = None

    # ------------------------------------------------------------------------------ firing
    def trigger(self, reason: str) -> KillSwitchReport:
        """An operator (or another component) turns the kill switch on and runs the workflow."""
        self._manager.risk_state.activate_kill_switch(reason, self._clock())
        return self.run_workflow()

    def check(self) -> KillSwitchReport | None:
        """Call on every supervisor tick. Runs the workflow once per activation, including one
        that was restored from disk after a restart."""
        state = self._manager.risk_state
        if not state.kill_switch_active:
            self._handled_reason = None
            return None
        if self._handled_reason == state.kill_switch_reason:
            return None
        return self.run_workflow()

    def run_workflow(self) -> KillSwitchReport:
        manager = self._manager
        state = manager.risk_state
        report = KillSwitchReport(reason=state.kill_switch_reason)
        report.entries_blocked = state.kill_switch_active

        for order in manager.store.active_orders():
            if order.state in CANCELLABLE:
                manager.cancel_order(order.client_order_id)
                report.cancelled_orders.append(order.client_order_id)

        for symbol in manager.tracked_symbols():
            manager.sync_exchange_stop(symbol)
        for symbol in manager.tracked_symbols():
            report.stops_ok[symbol] = (symbol, "stop") not in manager.blocks
        held = {p.symbol for a in manager.ledger.accounts.values() for p in a.positions.values()}
        report.stops_ok = {s: ok for s, ok in report.stops_ok.items() if s in held}

        reconciliation = manager.reconcile()
        report.reconciled = reconciliation.ok
        report.differences = dict(reconciliation.differences)

        self._handled_reason = state.kill_switch_reason
        self.last_report = report
        manager.store.system_event("kill_switch_workflow", report.summary(), self._clock())
        self._alerts.raise_alert(
            "kill_switch",
            "CRITICAL",
            f"KILL SWITCH: {report.reason}",
            f"{report.summary()} | policy {self.policy.value}: positions stay open and protected;"
            " manual review required to resume",
        )
        return report

    # ------------------------------------------------------------------------------ resume
    def resume(self, *, operator: str, reason: str) -> None:
        """Lift the kill switch after a fresh reconciliation. Never automatic."""
        manager = self._manager
        state = manager.risk_state
        if not state.kill_switch_active:
            raise ResumeRefusedError("the kill switch is not active")
        if not operator.strip() or not reason.strip():
            raise ResumeRefusedError("resuming needs an operator name and a reason")

        for symbol in manager.tracked_symbols():
            manager.sync_exchange_stop(symbol)
        reconciliation = manager.reconcile()
        problems: list[str] = []
        if not reconciliation.ok:
            problems.append(f"reconciliation differs: {reconciliation.differences or 'anomaly'}")
        if manager.blocks:
            problems.append(
                "symbols are blocked: "
                + "; ".join(f"{s} [{k}]" for (s, k) in sorted(manager.blocks))
            )
        if manager.store.active_orders():
            problems.append("orders are still unresolved")
        if problems:
            state.set_exchange_state_known(False)
            raise ResumeRefusedError("; ".join(problems))

        try:
            equity = manager.ledger.equity(self._marks())
        except LedgerError as exc:
            raise ResumeRefusedError(f"no mark price to value the books: {exc}") from exc
        state.resume_kill_switch(
            operator=operator, reason=reason, current_equity=equity, now_ms=self._clock()
        )
        self._handled_reason = None
        self._alerts.resolve("kill_switch")
        self._alerts.raise_alert(
            "kill_switch_resumed", "INFO", "Kill switch lifted", f"{operator}: {reason}"
        )
