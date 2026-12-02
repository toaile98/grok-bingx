"""One supervision cycle: risk limits, kill switch, periodic reconciliation, health.

``tick`` is meant to be called every few seconds by whatever runs the process. It never opens a
position. The order inside a tick matters: limits first (a drawdown can switch the kill switch on),
then the kill-switch workflow, then reconciliation (which also notices a stop that fired), then the
health snapshot that reports what is left.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from hedge_fund.execution.kill_switch import KillSwitchController, KillSwitchReport
from hedge_fund.execution.order_manager import OrderManager, ReconciliationReport
from hedge_fund.monitoring.alerts import AlertDispatcher
from hedge_fund.monitoring.health import HealthMonitor, HealthSnapshot
from hedge_fund.portfolio.ledger import LedgerError


@dataclass
class TickResult:
    health: HealthSnapshot
    kill_switch: KillSwitchReport | None = None
    reconciliation: ReconciliationReport | None = None
    risk_events: list[str] = field(default_factory=list)


class Supervisor:
    def __init__(
        self,
        manager: OrderManager,
        kill_switch: KillSwitchController,
        monitor: HealthMonitor,
        alerts: AlertDispatcher,
        clock_ms: Callable[[], int],
        marks: Callable[[], Mapping[str, Decimal]],
        *,
        reconcile_every_s: float = 60.0,
    ) -> None:
        self._manager = manager
        self._kill_switch = kill_switch
        self._monitor = monitor
        self._alerts = alerts
        self._clock = clock_ms
        self._marks = marks
        self._reconcile_every_ms = int(reconcile_every_s * 1000)
        self._last_reconcile_ms: int | None = None

    def tick(self) -> TickResult:
        manager = self._manager
        now = self._clock()
        risk_events: list[str] = []
        try:
            raised = manager.risk_state.update(now, manager.ledger, dict(self._marks()))
            risk_events = [f"{e.kind}: {e.detail}" for e in raised]
        except (LedgerError, KeyError):
            pass  # no mark prices: the health snapshot reports it; limits are not re-evaluated

        for event in risk_events:
            self._alerts.raise_alert(f"risk:{event}", "WARNING", "Risk limit reached", event)

        kill = self._kill_switch.check()

        reconciliation: ReconciliationReport | None = None
        due = (
            self._last_reconcile_ms is None
            or now - self._last_reconcile_ms >= self._reconcile_every_ms
        )
        if due:
            reconciliation = manager.reconcile()
            self._last_reconcile_ms = now
            for trade in reconciliation.closed_trades:
                if trade.reason == "exchange_stop":
                    self._alerts.raise_alert(
                        f"stop_fired:{trade.symbol}:{now}",
                        "CRITICAL",
                        f"Exchange stop fired on {trade.symbol}",
                        f"{trade.strategy_id} closed at {trade.exit_price}, "
                        f"net {trade.net_pnl:.4f}; the bot is paused for manual review",
                    )

        return TickResult(self._monitor.check(), kill, reconciliation, risk_events)
