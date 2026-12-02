"""Health snapshot and edge-triggered alerts (plan section 13, "Required monitoring").

``HealthMonitor.check`` reads the state, never changes it. A condition alerts when it appears and
again only after the dispatcher's repeat interval; when it goes away its key is re-armed. The
portfolio equity (and each bot's) is stored as an equity snapshot at most once per
``snapshot_every_s``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from hedge_fund.execution.order_manager import OrderManager
from hedge_fund.execution.startup import Check
from hedge_fund.monitoring.alerts import AlertDispatcher, Severity
from hedge_fund.portfolio.ledger import LedgerError

ZERO = Decimal(0)


@dataclass(frozen=True)
class HealthSnapshot:
    time_ms: int
    exchange_state_known: bool
    kill_switch: bool
    daily_halt: bool
    paused: dict[str, str]
    blocks: dict[str, str]
    unresolved_orders: int
    oldest_unresolved_s: float
    data_problems: list[str]
    portfolio_equity: Decimal | None = None
    bot_equity: dict[str, Decimal] = field(default_factory=dict)
    gross_exposure: Decimal | None = None  # multiples of portfolio equity
    net_exposure: Decimal | None = None
    fees_total: Decimal = ZERO
    funding_total: Decimal = ZERO
    db_bytes: int | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def healthy(self) -> bool:
        return not self.problems


class HealthMonitor:
    def __init__(
        self,
        manager: OrderManager,
        alerts: AlertDispatcher,
        clock_ms: Callable[[], int],
        marks: Callable[[], Mapping[str, Decimal]],
        *,
        data_checks: Callable[[], Sequence[Check]] = lambda: (),
        db_path: Path | None = None,
        unresolved_after_s: float = 120.0,
        snapshot_every_s: float = 60.0,
    ) -> None:
        self._manager = manager
        self._alerts = alerts
        self._clock = clock_ms
        self._marks = marks
        self._data = data_checks
        self._db_path = db_path
        self._unresolved_after_s = unresolved_after_s
        self._snapshot_every_ms = int(snapshot_every_s * 1000)
        self._last_snapshot_ms: int | None = None
        self._first_seen: dict[str, int] = {}  # unresolved order -> first time seen
        self._tracked_block_keys: set[str] = set()
        self._tracked_paused: set[str] = set()

    def _condition(
        self, key: str, active: bool, severity: Severity, title: str, detail: str = ""
    ) -> None:
        if active:
            self._alerts.raise_alert(key, severity, title, detail)
        else:
            self._alerts.resolve(key)

    def check(self) -> HealthSnapshot:
        manager = self._manager
        state = manager.risk_state
        now = self._clock()
        problems: list[str] = []

        blocks = {f"{s} [{k}]": v for (s, k), v in sorted(manager.blocks.items())}
        for (symbol, kind), reason in sorted(manager.blocks.items()):
            severity: Severity = "CRITICAL" if kind == "anomaly" else "WARNING"
            self._condition(
                f"block:{symbol}:{kind}", True, severity, f"{symbol} blocked ({kind})", reason
            )
            problems.append(f"{symbol} blocked ({kind})")
        live_blocks = {f"block:{s}:{k}" for (s, k) in manager.blocks}
        for key in [k for k in self._tracked_block_keys if k not in live_blocks]:
            self._alerts.resolve(key)
        self._tracked_block_keys = live_blocks

        active = manager.store.active_orders()
        ids = {o.client_order_id for o in active}
        self._first_seen = {c: t for c, t in self._first_seen.items() if c in ids}
        for cid in ids:
            self._first_seen.setdefault(cid, now)
        oldest = max(((now - t) / 1000 for t in self._first_seen.values()), default=0.0)
        stuck = oldest > self._unresolved_after_s
        self._condition(
            "stuck_orders",
            stuck,
            "WARNING",
            "Orders unresolved for too long",
            f"{len(active)} unresolved, oldest {oldest:.0f}s",
        )
        if stuck:
            problems.append("unresolved orders")

        data_problems = self._data_problems()
        self._condition(
            "data", bool(data_problems), "WARNING", "Market data problem", "; ".join(data_problems)
        )
        problems += [f"data: {p}" for p in data_problems]

        self._condition(
            "exchange_unknown",
            not state.exchange_state_known,
            "WARNING",
            "Exchange state unknown: entries are refused",
        )
        if not state.exchange_state_known:
            problems.append("exchange state unknown")
        for bot, why in sorted(state.paused.items()):
            self._condition(f"paused:{bot}", True, "WARNING", f"{bot} is paused", why)
        for key in [k for k in self._tracked_paused if k not in state.paused]:
            self._alerts.resolve(f"paused:{key}")
        self._tracked_paused = set(state.paused)
        self._condition("daily_halt", state.daily_halt_active, "WARNING", "Daily loss halt is on")
        if state.kill_switch_active:
            problems.append("kill switch active")

        portfolio, bot_equity, gross, net, fees, funding = self._valuation(problems)
        snapshot = HealthSnapshot(
            time_ms=now,
            exchange_state_known=state.exchange_state_known,
            kill_switch=state.kill_switch_active,
            daily_halt=state.daily_halt_active,
            paused=dict(state.paused),
            blocks=blocks,
            unresolved_orders=len(active),
            oldest_unresolved_s=oldest,
            data_problems=data_problems,
            portfolio_equity=portfolio,
            bot_equity=bot_equity,
            gross_exposure=gross,
            net_exposure=net,
            fees_total=fees,
            funding_total=funding,
            db_bytes=self._db_bytes(),
            problems=problems,
        )
        self._store_snapshot(snapshot)
        return snapshot

    # ---------------------------------------------------------------------------- helpers
    def _data_problems(self) -> list[str]:
        try:
            return [f"{c.name}: {c.detail}" for c in self._data() if not c.ok]
        except Exception as exc:  # a probe that cannot answer is a problem, not a crash
            return [f"data check failed: {type(exc).__name__}"]

    def _valuation(
        self, problems: list[str]
    ) -> tuple[
        Decimal | None, dict[str, Decimal], Decimal | None, Decimal | None, Decimal, Decimal
    ]:
        ledger = self._manager.ledger
        fees = sum((a.fees_paid for a in ledger.accounts.values()), ZERO)
        funding = sum((a.funding_paid for a in ledger.accounts.values()), ZERO)
        try:
            marks = dict(self._marks())
            equity = ledger.equity(marks)
            bots = {sid: a.equity(marks) for sid, a in ledger.accounts.items()}
            gross = ledger.gross_notional(marks) / equity if equity > 0 else None
            net = ledger.net_signed_notional(marks) / equity if equity > 0 else None
        except (LedgerError, KeyError) as exc:
            self._condition(
                "no_marks",
                True,
                "WARNING",
                "Cannot value the books",
                f"{type(exc).__name__}: {exc}",
            )
            problems.append("cannot value the books")
            return None, {}, None, None, fees, funding
        self._condition("no_marks", False, "WARNING", "")
        return equity, bots, gross, net, fees, funding

    def _db_bytes(self) -> int | None:
        try:
            return None if self._db_path is None else self._db_path.stat().st_size
        except OSError:
            return None

    def _store_snapshot(self, snap: HealthSnapshot) -> None:
        if snap.portfolio_equity is None:
            return
        if (
            self._last_snapshot_ms is not None
            and snap.time_ms - self._last_snapshot_ms < self._snapshot_every_ms
        ):
            return
        store = self._manager.store
        store.record_equity_snapshot(None, snap.portfolio_equity, snap.time_ms)
        for sid, equity in snap.bot_equity.items():
            store.record_equity_snapshot(sid, equity, snap.time_ms)
        self._last_snapshot_ms = snap.time_ms
