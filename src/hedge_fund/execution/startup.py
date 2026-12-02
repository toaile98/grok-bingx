"""Safe startup (plan section 13, "Restart/recovery").

On every start or reconnect the process begins in SAFE_STARTUP, where no entry can be approved
(``exchange_state_known`` is False after a restart). It becomes READY only when every check below
passes; any failure leaves it BLOCKED and the Risk Engine keeps refusing entries. Exits are never
blocked by this (closing cuts risk).

Checks: unsent orders settled, position mode is One-way, the exchange contract rules match the
ones the sizing uses, the books reconcile with the exchange, market data is fresh, nothing the
Order Manager cannot explain is pending. A kill switch or pause restored from disk is NOT cleared
here; it is reported, and only an operator removes it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.execution.order_manager import OrderManager
from hedge_fund.monitoring.alerts import AlertDispatcher

STARTUP_KEY = "startup"


class StartupState(StrEnum):
    SAFE_STARTUP = "SAFE_STARTUP"
    READY = "READY"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class StartupReport:
    state: StartupState
    checks: list[Check] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # things that are not failures but matter

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]

    @property
    def entries_possible(self) -> bool:
        """READY and nothing restored from disk that still forbids entries."""
        return self.state == StartupState.READY and not self.notes


def _rules_differences(
    configured: Mapping[str, InstrumentRules], exchange: Mapping[str, InstrumentRules]
) -> list[str]:
    problems: list[str] = []
    for symbol, mine in sorted(configured.items()):
        theirs = exchange.get(symbol)
        if theirs is None:
            problems.append(f"{symbol}: the exchange does not list this contract")
        elif theirs != mine:
            problems.append(f"{symbol}: configured {mine} but the exchange says {theirs}")
    return problems


class StartupSequence:
    def __init__(
        self,
        manager: OrderManager,
        *,
        position_mode_is_one_way: Callable[[], bool],
        exchange_rules: Callable[[], Mapping[str, InstrumentRules]],
        data_checks: Callable[[], Sequence[Check]] = lambda: (),
        alerts: AlertDispatcher | None = None,
        clock_ms: Callable[[], int],
    ) -> None:
        self._manager = manager
        self._one_way = position_mode_is_one_way
        self._rules = exchange_rules
        self._data = data_checks
        self._alerts = alerts
        self._clock = clock_ms

    def run(self) -> StartupReport:
        manager = self._manager
        state = manager.risk_state
        state.set_exchange_state_known(False)  # SAFE_STARTUP: nothing is approved from here on
        report = StartupReport(StartupState.SAFE_STARTUP)
        report.checks.append(Check("books_loaded", True, f"{len(manager.ledger.accounts)} bots"))

        manager.recover()
        report.checks.append(Check("unsent_orders_settled", True))

        report.checks.append(self._probe("position_mode_one_way", self._check_mode))
        report.checks.append(self._probe("contract_rules_match", self._check_rules))
        reconciliation = manager.reconcile()
        report.checks.append(
            Check(
                "books_match_exchange",
                reconciliation.ok,
                "; ".join(f"{s}: {d}" for s, d in reconciliation.differences.items())
                or ("anomaly block" if manager.blocks else ""),
            )
        )
        report.checks.append(
            Check(
                "no_symbol_blocked",
                not manager.blocks,
                "; ".join(f"{s} [{k}]: {v}" for (s, k), v in sorted(manager.blocks.items())),
            )
        )
        report.checks.append(self._probe("market_data_fresh", self._check_data))

        if state.kill_switch_active:
            report.notes.append(f"kill switch is on: {state.kill_switch_reason}")
        for bot, why in sorted(state.paused.items()):
            report.notes.append(f"{bot} is paused: {why}")
        if state.daily_halt_active:
            report.notes.append("daily loss halt is active")

        if report.failed:
            report.state = StartupState.BLOCKED
            state.set_exchange_state_known(False)  # a reconcile that passed must not undo this
        else:
            report.state = StartupState.READY
            state.set_exchange_state_known(True)
        self._announce(report)
        manager.store.set_state(
            STARTUP_KEY,
            json.loads(
                json.dumps(
                    {
                        "state": report.state.value,
                        "failed": [f"{c.name}: {c.detail}" for c in report.failed],
                        "notes": report.notes,
                    }
                )
            ),
            self._clock(),
        )
        manager.store.system_event(
            "startup",
            f"{report.state.value}; failed={[c.name for c in report.failed]}",
            self._clock(),
        )
        return report

    # ----------------------------------------------------------------------------- checks
    def _probe(self, name: str, check: Callable[[], Check | Sequence[Check]]) -> Check:
        try:
            result = check()
        except Exception as exc:  # fail closed: a probe that cannot answer is a failed check
            return Check(name, False, f"could not be checked: {type(exc).__name__}")
        if isinstance(result, Check):
            return result
        bad = [c for c in result if not c.ok]
        return Check(name, not bad, "; ".join(f"{c.name}: {c.detail}" for c in bad))

    def _check_mode(self) -> Check:
        ok = self._one_way()
        return Check(
            "position_mode_one_way", ok, "" if ok else "the account is not in One-way mode (D-2)"
        )

    def _check_rules(self) -> Check:
        problems = _rules_differences(self._manager.rules, self._rules())
        return Check("contract_rules_match", not problems, "; ".join(problems))

    def _check_data(self) -> Sequence[Check]:
        return self._data()

    def _announce(self, report: StartupReport) -> None:
        if self._alerts is None:
            return
        if report.state == StartupState.BLOCKED:
            self._alerts.raise_alert(
                "startup",
                "CRITICAL",
                "Startup blocked: entries stay refused",
                "; ".join(f"{c.name}: {c.detail}" for c in report.failed),
            )
        else:
            self._alerts.resolve("startup")
            if report.notes:
                self._alerts.raise_alert(
                    "startup_notes", "WARNING", "Started with restrictions", "; ".join(report.notes)
                )
