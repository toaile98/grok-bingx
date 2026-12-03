"""Stateful risk controls: kill switch, bot pauses, daily halt, drawdown high-water marks.

Only a human resumes a bot or the kill switch (plan 6.4). Nothing here lowers a limit or resumes
by itself. The daily-loss halt is the one time-based state: it ends at the next UTC day, because
it is defined per day (docs/account_model.md section 5).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from hedge_fund.config.models import RiskParams
from hedge_fund.portfolio.ledger import ClosedTrade, PortfolioLedger

ZERO = Decimal(0)
DAY_MS = 86_400_000


@dataclass(frozen=True)
class RiskEvent:
    kind: str
    strategy_id: str | None
    time_ms: int
    detail: str


class RiskState:
    def __init__(self, params: RiskParams) -> None:
        self._params = params
        self.kill_switch_active = False
        self.kill_switch_reason = ""
        self.paused: dict[str, str] = {}
        # Fail closed: nothing is approved until the Order Manager has reconciled with the exchange.
        self.exchange_state_known = False
        self.daily_halt_active = False
        self.events: list[RiskEvent] = []
        self._day: int | None = None
        self._day_start_equity = ZERO
        self._portfolio_hwm = ZERO
        self._bot_hwm: dict[str, Decimal] = {}
        # Durable storage hooks (Sprint 10). ``_persist`` receives a JSON-safe snapshot whenever
        # the state changes; ``_event_sink`` receives every event as it is raised.
        self._persist: Callable[[dict[str, Any]], None] | None = None
        self._event_sink: Callable[[RiskEvent], None] | None = None
        self._last_saved: dict[str, Any] | None = None

    def attach_storage(
        self,
        persist: Callable[[dict[str, Any]], None],
        event_sink: Callable[[RiskEvent], None],
    ) -> None:
        self._persist = persist
        self._event_sink = event_sink

    def snapshot(self) -> dict[str, Any]:
        """Everything that must survive a restart. ``exchange_state_known`` is deliberately absent:
        after a restart nothing is known until the exchange has been reconciled."""
        return {
            "kill_switch_active": self.kill_switch_active,
            "kill_switch_reason": self.kill_switch_reason,
            "paused": dict(self.paused),
            "daily_halt_active": self.daily_halt_active,
            "day": self._day,
            "day_start_equity": str(self._day_start_equity),
            "portfolio_hwm": str(self._portfolio_hwm),
            "bot_hwm": {k: str(v) for k, v in self._bot_hwm.items()},
        }

    def restore(self, data: Mapping[str, Any]) -> None:
        """Load a snapshot. Only ever makes the state stricter or equal to what was saved."""
        self.kill_switch_active = bool(data["kill_switch_active"])
        self.kill_switch_reason = str(data["kill_switch_reason"])
        self.paused = {str(k): str(v) for k, v in data["paused"].items()}
        self.daily_halt_active = bool(data["daily_halt_active"])
        self._day = None if data["day"] is None else int(data["day"])
        self._day_start_equity = Decimal(data["day_start_equity"])
        self._portfolio_hwm = Decimal(data["portfolio_hwm"])
        self._bot_hwm = {str(k): Decimal(v) for k, v in data["bot_hwm"].items()}
        self.exchange_state_known = False
        self._last_saved = self.snapshot()

    def _save(self) -> None:
        if self._persist is None:
            return
        current = self.snapshot()
        if current != self._last_saved:
            self._persist(current)
            self._last_saved = current

    def _record(self, kind: str, strategy_id: str | None, now_ms: int, detail: str) -> RiskEvent:
        event = RiskEvent(kind, strategy_id, now_ms, detail)
        self.events.append(event)
        if self._event_sink is not None:
            self._event_sink(event)
        return event

    def activate_kill_switch(self, reason: str, now_ms: int) -> bool:
        """Turn the kill switch on (operator or workflow). True if it was off before."""
        if not reason.strip():
            raise ValueError("a kill switch needs a reason")
        if self.kill_switch_active:
            return False
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        self._record("kill_switch", None, now_ms, reason)
        self._save()
        return True

    # ----------------------------------------------------------------------------- updates
    def update(
        self, now_ms: int, ledger: PortfolioLedger, marks: Mapping[str, Decimal]
    ) -> list[RiskEvent]:
        """Re-evaluate every limit at ``now_ms``. Returns the events raised by this call."""
        limits = self._params.portfolio
        raised: list[RiskEvent] = []
        equity = ledger.equity(marks)

        day = now_ms // DAY_MS
        if self._day is None or day != self._day:
            self._day = day
            self._day_start_equity = equity
            self.daily_halt_active = False
        self._portfolio_hwm = max(self._portfolio_hwm, equity)

        if not self.daily_halt_active and equity < self._day_start_equity * (
            1 - limits.daily_loss_limit
        ):
            self.daily_halt_active = True
            raised.append(
                self._record(
                    "daily_loss_halt",
                    None,
                    now_ms,
                    f"equity {equity:.2f} below {limits.daily_loss_limit:.1%} loss from "
                    f"day start {self._day_start_equity:.2f}",
                )
            )

        if not self.kill_switch_active and equity < self._portfolio_hwm * (
            1 - limits.portfolio_drawdown_kill_switch
        ):
            self.kill_switch_active = True
            self.kill_switch_reason = (
                f"portfolio drawdown: equity {equity:.2f} vs high-water {self._portfolio_hwm:.2f}"
            )
            raised.append(self._record("kill_switch", None, now_ms, self.kill_switch_reason))

        for strategy_id, account in ledger.accounts.items():
            bot_equity = account.equity(marks)
            hwm = max(self._bot_hwm.get(strategy_id, bot_equity), bot_equity)
            self._bot_hwm[strategy_id] = hwm
            if strategy_id not in self.paused and bot_equity < hwm * (
                1 - limits.bot_drawdown_limit
            ):
                reason = f"bot drawdown: equity {bot_equity:.2f} vs high-water {hwm:.2f}"
                self.paused[strategy_id] = reason
                raised.append(self._record("bot_paused", strategy_id, now_ms, reason))
        self._save()
        return raised

    def on_trade_closed(self, trade: ClosedTrade, now_ms: int) -> RiskEvent | None:
        """Realized loss above max_loss_multiple x risk budget: risk event and pause (plan 6.1)."""
        cap = self._params.max_loss_multiple * trade.risk_budget
        if trade.net_pnl < 0 and -trade.net_pnl > cap:
            reason = (
                f"realized loss {-trade.net_pnl:.2f} exceeds {self._params.max_loss_multiple}x "
                f"risk budget ({cap:.2f}) on {trade.symbol}"
            )
            self.paused[trade.strategy_id] = reason
            event = self._record("max_loss_exceeded", trade.strategy_id, now_ms, reason)
            self._save()
            return event
        return None

    def on_exchange_stop(self, trades: list[ClosedTrade], now_ms: int) -> list[RiskEvent]:
        """An exchange stop fired: the app-side stop did not act. Pause every bot involved."""
        raised: list[RiskEvent] = []
        for trade in trades:
            reason = f"exchange stop triggered on {trade.symbol}; manual review required"
            self.paused[trade.strategy_id] = reason
            raised.append(
                self._record("exchange_stop_triggered", trade.strategy_id, now_ms, reason)
            )
        self._save()
        return raised

    def set_exchange_state_known(self, known: bool) -> None:
        self.exchange_state_known = known

    # ------------------------------------------------------------------------ manual resume
    def resume_bot(
        self,
        strategy_id: str,
        *,
        operator: str,
        reason: str,
        current_equity: Decimal,
        now_ms: int,
        reset_high_water: bool = True,
    ) -> None:
        """Resets the bot's high-water mark to its current equity unless told to keep it.

        ``reset_high_water=False`` is used by the owner-authorised one-week run (D-M9) for the one
        pause it may lift by itself (an exchange stop that fired); the drawdown base then stays
        where it was, so the 8 % bot drawdown limit is not loosened by the resume.
        """
        _require_text(operator, reason)
        if strategy_id not in self.paused:
            raise ValueError(f"{strategy_id} is not paused")
        del self.paused[strategy_id]
        if reset_high_water:
            self._bot_hwm[strategy_id] = current_equity
        self._record("bot_resumed", strategy_id, now_ms, f"{operator}: {reason}")
        self._save()

    def resume_kill_switch(
        self, *, operator: str, reason: str, current_equity: Decimal, now_ms: int
    ) -> None:
        _require_text(operator, reason)
        if not self.kill_switch_active:
            raise ValueError("kill switch is not active")
        self.kill_switch_active = False
        self.kill_switch_reason = ""
        self._portfolio_hwm = current_equity
        self._record("kill_switch_resumed", None, now_ms, f"{operator}: {reason}")
        self._save()


def _require_text(operator: str, reason: str) -> None:
    if not operator.strip() or not reason.strip():
        raise ValueError("a manual resume needs an operator name and a reason")
