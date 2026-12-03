"""The run engine of the owner-authorised one-week VST run (decision D-M9).

It adds nothing to the order path: every bar close goes ``BotRunner`` -> ``SignalPipeline`` ->
Risk Engine -> Order Manager -> exchange gateway. The engine only decides *when* to feed bars, and
when the run must stop:

* the deadline (``run_days`` after the persisted start) ends the run;
* a portfolio loss of ``portfolio_loss_stop`` of the allocated capital halts it;
* so do an active kill switch, an unexplained-state block, a position without a verified stop for
  longer than the grace period, and an exchange state that stays unknown.

"Halt" means: kill switch on (entries blocked), working orders cancelled, then every open position
is closed through the same Risk-Engine-approved exit path, retried on every tick until the books
and the exchange are flat. The final status is persisted, so a restart cannot resume a halted run.

The one pause the engine lifts by itself is "an exchange stop fired" (without resetting the bot's
high-water mark), at most ``max_auto_resumes_per_24h`` times per bot per day. Drawdown and
max-loss pauses stay until an operator acts.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

from hedge_fund.backtesting.engine import Strategy
from hedge_fund.bots.dip_buyer import DipBuyer
from hedge_fund.bots.funding_hunter import FundingHunter
from hedge_fund.bots.rotator import Rotator
from hedge_fund.bots.rotator.strategy import RotatorPlan
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker
from hedge_fund.bots.trend_rider import TrendRider
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.execution.kill_switch import KillSwitchController
from hedge_fund.execution.order_manager import BotRequest, OrderManager
from hedge_fund.execution.startup import StartupSequence, StartupState
from hedge_fund.execution.supervisor import Supervisor
from hedge_fund.market_data.timeframes import interval_ms
from hedge_fund.risk.engine import ExitProposal, RiskEngine
from hedge_fund.signals import BotRunner, Signal, SignalPipeline
from hedge_fund.vstrun.feed import MarketFeed
from hedge_fund.vstrun.settings import RunSettings

STATE_KEY = "vst_run"
RESUME_KEY = "run_resumes"
ROTATOR_EXIT_KEY = "run_rotator_exits"
BAR_KEY = "run_bar"
HISTORY_BARS = 1000
DAILY_BARS = 400
DAY_MS = 86_400_000
STARTUP_RETRY_MS = 60_000
ROTATOR_ID = "rotator"
AUTO_RESUMABLE = "exchange stop triggered"
OPERATOR = "week-run-auto"

Status = Literal["RUNNING", "HALTING", "HALTED", "COMPLETED"]
FINAL: tuple[Status, ...] = ("HALTED", "COMPLETED")

STRATEGIES: dict[str, Callable[[], Strategy]] = {
    "trend_rider": TrendRider,
    "dip_buyer": DipBuyer,
    "squeeze_breaker": SqueezeBreaker,
    "funding_hunter": FundingHunter,
}


class RotatorLike(Protocol):
    def decide(
        self,
        daily: Mapping[str, list[Candle]],
        held: list[str],
        now_ms: int,
        last_exit_ms: Mapping[str, int],
    ) -> RotatorPlan: ...


@dataclass(frozen=True)
class TickReport:
    status: Status
    notes: tuple[str, ...] = ()


class RunEngine:
    def __init__(
        self,
        *,
        settings: RunSettings,
        marks: dict[str, Decimal],
        bot_timeframes: Mapping[str, str],
        manager: OrderManager,
        risk: RiskEngine,
        pipeline: SignalPipeline,
        supervisor: Supervisor,
        kill_switch: KillSwitchController,
        startup: StartupSequence,
        feed: MarketFeed,
        clock_ms: Callable[[], int],
        initial_equity: Mapping[str, Decimal],
        log: Callable[[str], None] = lambda _m: None,
        rotator: RotatorLike | None = None,
    ) -> None:
        self._settings = settings
        self._timeframes = dict(bot_timeframes)
        self._manager = manager
        self._risk = risk
        self._pipeline = pipeline
        self._supervisor = supervisor
        self._kill = kill_switch
        self._startup = startup
        self._feed = feed
        self._clock = clock_ms
        self._initial = dict(initial_equity)
        self._log = log
        self._rotator: RotatorLike = rotator if rotator is not None else Rotator()
        # the same dict the supervisor, health monitor and kill switch read
        self.marks = marks
        self._first_seen: dict[str, int] = {}
        self._last_startup_ms: int | None = None
        self._startup_ready = False
        self._unknown_since: int | None = None
        self._error_count = 0
        self._recent: deque[str] = deque(maxlen=30)
        self._strategies: dict[tuple[str, str], Strategy] = {}
        self._runners: dict[tuple[str, str], BotRunner] = {}
        for bot, timeframe in self._timeframes.items():
            factory = STRATEGIES.get(bot)
            if factory is None:
                continue  # the Rotator is portfolio-level and handled in ``_rotator_step``
            for symbol in settings.symbols:
                strategy = factory()
                self._strategies[(bot, symbol)] = strategy
                self._runners[(bot, symbol)] = BotRunner(
                    bot_id=bot,
                    symbol=symbol,
                    strategy=strategy,
                    pipeline=pipeline,
                    ledger=manager.ledger,
                    interval_ms=interval_ms(timeframe),
                    clock_ms=clock_ms,
                )
        self._state: dict[str, Any] = {}

    # ------------------------------------------------------------------------------- state
    @property
    def store(self) -> Any:
        return self._manager.store

    @property
    def status(self) -> Status:
        return self._state.get("status", "RUNNING")  # type: ignore[no-any-return]

    def _save_state(self) -> None:
        self.store.set_state(STATE_KEY, json.loads(json.dumps(self._state)), self._clock())

    def begin(self) -> bool:
        """Load the persisted run, or start a new one. True when this call started a new run."""
        saved = self.store.get_state(STATE_KEY)
        now = self._clock()
        if saved is not None:
            self._state = saved
            self._log(f"resuming run: status {self.status}, ends {self._state['ends_ms']}")
            return False
        self._state = {
            "status": "RUNNING",
            "started_ms": now,
            "ends_ms": now + self._settings.run_ms,
            "final_status": "",
            "halt_reason": "",
            "initial_equity": {k: str(v) for k, v in self._initial.items()},
        }
        self._save_state()
        self.store.system_event("vst_run", f"started; ends at {self._state['ends_ms']}", now)
        for (bot, symbol), _ in self._runners.items():
            step = interval_ms(self._timeframes[bot])
            self._set_marker(bot, symbol, now // step * step - step)
        self._set_marker(ROTATOR_ID, "*", now // DAY_MS * DAY_MS - DAY_MS)
        return True

    # ------------------------------------------------------------------------------ markers
    def _marker_key(self, bot: str, symbol: str) -> str:
        return f"{BAR_KEY}:{bot}:{symbol}"

    def _marker(self, bot: str, symbol: str, default: int) -> int:
        value = self.store.get_state(self._marker_key(bot, symbol))
        return default if value is None else int(value["open_ms"])

    def _set_marker(self, bot: str, symbol: str, open_ms: int) -> None:
        self.store.set_state(self._marker_key(bot, symbol), {"open_ms": open_ms}, self._clock())

    # ---------------------------------------------------------------------------------- tick
    def tick(self) -> TickReport:
        if self.status in FINAL:
            return TickReport(self.status)
        notes: list[str] = []
        now = self._clock()
        try:
            self._refresh_marks(notes)
            if self.status == "HALTING":
                self._flatten(notes)
                return TickReport(self.status, tuple(notes))
            self._maybe_startup(now)
            self._supervisor.tick()
            if not self._startup_ready:
                # the supervisor's reconciliation must not undo a failed or missing start-up
                self._manager.risk_state.set_exchange_state_known(False)
            reason = self._stop_reason(now)
            if reason is not None:
                self._begin_halt(*reason)
                self._flatten(notes)
                return TickReport(self.status, tuple(notes))
            self._auto_resume(now, notes)
            if self._manager.risk_state.exchange_state_known:
                self._process_bars(now, notes)
                self._rotator_step(now, notes)
            self._error_count = 0
        except Exception as exc:  # noqa: BLE001 - a tick must never kill the process
            self._error_count += 1
            message = f"tick error {type(exc).__name__}: {str(exc)[:160]}"
            notes.append(message)
            self._log(message)
            if self._error_count >= self._settings.unknown_state_grace_minutes * 60 // max(
                1, self._settings.tick_seconds
            ):
                self._begin_halt("HALTED", f"{self._error_count} consecutive tick errors")
        return TickReport(self.status, tuple(notes))

    def _refresh_marks(self, notes: list[str]) -> None:
        for symbol in self._settings.symbols:
            try:
                self.marks[symbol] = self._feed.price(symbol)
            except Exception as exc:  # noqa: BLE001 - keep the last mark, say so
                notes.append(f"price {symbol} failed: {type(exc).__name__}")

    def _maybe_startup(self, now: int) -> None:
        state = self._manager.risk_state
        if self._startup_ready and state.exchange_state_known:
            self._unknown_since = None
            return
        if not state.exchange_state_known:
            self._startup_ready = False  # whatever lost the state needs a fresh start-up
        if self._unknown_since is None:
            self._unknown_since = now
        if self._last_startup_ms is None or now - self._last_startup_ms >= STARTUP_RETRY_MS:
            self._last_startup_ms = now
            report = self._startup.run()
            self._log(f"startup {report.state.value} {[c.name for c in report.failed]}")
            self._startup_ready = report.state == StartupState.READY
            if self._startup_ready:
                self._unknown_since = None

    # ------------------------------------------------------------------------ stop conditions
    def _stop_reason(self, now: int) -> tuple[Literal["HALTED", "COMPLETED"], str] | None:
        if now >= int(self._state["ends_ms"]):
            return "COMPLETED", "the 7-day run ended"
        state = self._manager.risk_state
        initial_total = sum(self._initial.values(), Decimal(0))
        try:
            equity = self._manager.ledger.equity(self.marks)
        except Exception:  # noqa: BLE001 - no marks yet: the other checks still apply
            equity = initial_total
        floor = initial_total * (1 - self._settings.portfolio_loss_stop)
        if equity <= floor:
            return "HALTED", f"portfolio loss stop: equity {equity:.2f} <= {floor:.2f}"
        if state.kill_switch_active:
            return "HALTED", f"kill switch: {state.kill_switch_reason}"
        anomalies = [f"{s} {v}" for (s, k), v in self._manager.blocks.items() if k == "anomaly"]
        if anomalies:
            return "HALTED", "unexplained state: " + "; ".join(anomalies)
        grace_ms = self._settings.unprotected_grace_minutes * 60_000
        active_keys = set()
        for symbol, kind in self._manager.blocks:
            if kind != "stop":
                continue
            key = f"stop:{symbol}"
            active_keys.add(key)
            first = self._first_seen.setdefault(key, now)
            if now - first >= grace_ms:
                return "HALTED", f"{symbol} has had no verified exchange stop for too long"
        self._first_seen = {k: v for k, v in self._first_seen.items() if k in active_keys}
        if (
            self._unknown_since is not None
            and now - self._unknown_since >= self._settings.unknown_state_grace_minutes * 60_000
        ):
            return "HALTED", "exchange state stayed unknown"
        return None

    def _begin_halt(self, final: Literal["HALTED", "COMPLETED"], reason: str) -> None:
        if self.status != "RUNNING":
            return
        self._state["status"] = "HALTING"
        self._state["final_status"] = final
        self._state["halt_reason"] = reason
        self._save_state()
        self.store.system_event("vst_run", f"halting ({final}): {reason}", self._clock())
        self._log(f"HALTING ({final}): {reason}")

    def _flatten(self, notes: list[str]) -> None:
        manager = self._manager
        if not manager.risk_state.kill_switch_active:
            self._kill.trigger(f"week run stop: {self._state['halt_reason']}")
        else:
            self._kill.check()
        for bot, account in list(manager.ledger.accounts.items()):
            for symbol, position in list(account.positions.items()):
                mark = self.marks.get(symbol)
                if mark is None or mark <= 0:
                    notes.append(f"cannot close {bot} {symbol}: no mark price")
                    continue
                try:
                    decision = self._risk.evaluate_exit(ExitProposal(bot, symbol))
                    if not decision.approved:
                        notes.append(f"exit {bot} {symbol} refused: {decision.reasons}")
                        continue
                    signed = -decision.quantity if position.side == "LONG" else decision.quantity
                    result = manager.submit_batch(
                        symbol, [BotRequest(bot, symbol, signed, "EXIT", decision)], self.marks
                    )
                    notes.append(f"exit {bot} {symbol}: {result.state.value}")
                except Exception as exc:  # noqa: BLE001 - retried on the next tick
                    notes.append(f"exit {bot} {symbol} failed: {type(exc).__name__}")
        flat = not any(a.positions for a in manager.ledger.accounts.values())
        if flat:
            report = manager.reconcile()
            if report.ok and not manager.store.active_orders():
                self._state["status"] = self._state["final_status"] or "HALTED"
                self._save_state()
                manager.store.system_event(
                    "vst_run", f"{self._state['status']}: flat and reconciled", self._clock()
                )
                self._log(f"run finished: {self._state['status']} ({self._state['halt_reason']})")

    # ---------------------------------------------------------------------------- auto resume
    def _auto_resume(self, now: int, notes: list[str]) -> None:
        settings = self._settings
        state = self._manager.risk_state
        if not settings.auto_resume_exchange_stop or state.kill_switch_active:
            return
        saved = self.store.get_state(RESUME_KEY) or {}
        for bot, why in list(state.paused.items()):
            if not why.startswith(AUTO_RESUMABLE):
                continue  # drawdown and max-loss pauses stay until an operator acts
            recent = [t for t in saved.get(bot, []) if now - int(t) < DAY_MS]
            if len(recent) >= settings.max_auto_resumes_per_24h:
                notes.append(f"{bot} stays paused: auto-resume limit reached")
                continue
            if self._manager.blocks:
                continue
            account = self._manager.ledger.accounts[bot]
            state.resume_bot(
                bot,
                operator=OPERATOR,
                reason="exchange stop booked; automatic resume allowed by D-M9",
                current_equity=account.equity(self.marks),
                now_ms=now,
                reset_high_water=False,
            )
            saved[bot] = [*recent, now]
            self.store.set_state(RESUME_KEY, saved, now)
            notes.append(f"{bot} resumed automatically after an exchange stop")
            self._log(f"auto-resume {bot} ({len(saved[bot])} in 24h)")

    # ------------------------------------------------------------------------------ bar flow
    def _process_bars(self, now: int, notes: list[str]) -> None:
        for (bot, symbol), runner in self._runners.items():
            timeframe = self._timeframes[bot]
            step = interval_ms(timeframe)
            expected = now // step * step - step
            if self._marker(bot, symbol, expected) >= expected:
                continue
            bars = self._feed.closed_bars(symbol, timeframe, now, HISTORY_BARS)
            if not bars or bars[-1].open_time_ms != expected:
                continue  # the new bar is not available yet: try again on the next tick
            strategy = self._strategies[(bot, symbol)]
            if isinstance(strategy, FundingHunter):
                strategy.set_funding(self._feed.funding(symbol, now))
            try:
                result = runner.on_bar_close(bars, self.marks)
            finally:
                self._set_marker(bot, symbol, expected)
            if result is not None:
                line = f"{bot} {symbol} {result.outcome} {'; '.join(result.reasons)[:120]}"
                self._recent.append(line)
                notes.append(line)
                self._log(line)

    def _rotator_step(self, now: int, notes: list[str]) -> None:
        if ROTATOR_ID not in self._timeframes:
            return
        day_start = now // DAY_MS * DAY_MS
        if self._marker(ROTATOR_ID, "*", day_start - DAY_MS) >= day_start - DAY_MS:
            return
        daily = {
            s: self._feed.closed_bars(s, "1d", now, DAILY_BARS) for s in self._settings.symbols
        }
        account = self._manager.ledger.accounts[ROTATOR_ID]
        held = sorted(account.positions)
        exits = {k: int(v) for k, v in (self.store.get_state(ROTATOR_EXIT_KEY) or {}).items()}
        plan = self._rotator.decide(daily, held, day_start, exits)
        for note in plan.notes:
            self._recent.append(f"rotator: {note}")
        signals: list[Signal] = []
        for symbol in plan.exits:
            bars = daily.get(symbol) or []
            if bars:
                signals.append(
                    self._rotator_signal(symbol, "exit", bars[-1].close, None, day_start)
                )
        for entry in plan.entries:
            signals.append(
                self._rotator_signal(
                    entry.symbol, "enter_long", entry.reference_price, entry.stop_price, day_start
                )
            )
        try:
            for signal in signals:
                result = self._pipeline.process(signal, self.marks)
                line = f"rotator {signal.symbol} {signal.action} {result.outcome}"
                self._recent.append(line)
                notes.append(line)
                if signal.action == "exit" and result.outcome == "ORDERED":
                    exits[signal.symbol] = now
                    self.store.set_state(ROTATOR_EXIT_KEY, dict(exits), now)
        finally:
            self._set_marker(ROTATOR_ID, "*", day_start - DAY_MS)

    def _rotator_signal(
        self,
        symbol: str,
        action: Literal["enter_long", "exit"],
        price: Decimal,
        stop: Decimal | None,
        bar_close_ms: int,
    ) -> Signal:
        return Signal(
            bot_id=ROTATOR_ID,
            symbol=symbol,
            action=action,
            bar_close_ms=bar_close_ms,
            reference_price=price,
            stop_price=stop,
            created_ms=self._clock(),
        )

    # ---------------------------------------------------------------------------------- status
    def snapshot(self) -> dict[str, Any]:
        manager = self._manager
        now = self._clock()
        try:
            equity: Decimal | None = manager.ledger.equity(self.marks)
        except Exception:  # noqa: BLE001
            equity = None
        initial_total = sum(self._initial.values(), Decimal(0))
        positions = [
            {
                "bot": bot,
                "symbol": symbol,
                "side": p.side,
                "quantity": str(p.quantity),
                "entry": str(p.entry_price),
                "stop": None if p.stop_price is None else str(p.stop_price),
            }
            for bot, account in manager.ledger.accounts.items()
            for symbol, p in account.positions.items()
        ]
        state = manager.risk_state
        return {
            "status": self.status,
            "halt_reason": self._state.get("halt_reason", ""),
            "final_status": self._state.get("final_status", ""),
            "started_ms": self._state.get("started_ms"),
            "ends_ms": self._state.get("ends_ms"),
            "now_ms": now,
            "initial_equity": str(initial_total),
            "equity": None if equity is None else str(equity),
            "pnl_pct": None
            if equity is None or initial_total == 0
            else str((equity / initial_total - 1) * 100),
            "positions": positions,
            "paused": dict(state.paused),
            "kill_switch": state.kill_switch_active,
            "exchange_state_known": state.exchange_state_known,
            "blocks": {f"{s} [{k}]": v for (s, k), v in manager.blocks.items()},
            "recent": list(self._recent),
            "marks": {k: str(v) for k, v in self.marks.items()},
        }
