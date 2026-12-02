"""Dip Buyer: pullback inside a 4h uptrend (spec: docs/strategies/dip_buyer.md v0.1.0, APPROVED).

The parameters are the values frozen by the spec. The bot is long only and emits direction and
stop only; quantity and approval belong to the sizing and Risk Engine layers.

The 4h trend filter is built from the 1h history passed in. A 4h bar counts only once its four 1h
bars have closed, so no decision uses a bar that is still forming.

State: it remembers when the last exit happened (for the cooldown). Call it once per closed bar, in
order, on a fresh instance per independent run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle

HOUR_MS = 3_600_000
HTF_MS = 4 * HOUR_MS


@dataclass(frozen=True)
class DipBuyerParams:
    """Defaults are the values in the spec. Validated so a typo cannot silently change them."""

    pullback_bars: int = 6
    sma_period: int = 20
    dip_atr: Decimal = Decimal("1.5")
    atr_period: int = 14
    stop_atr_mult: Decimal = Decimal(2)
    cooldown_bars: int = 4
    max_hold_bars: int = 48
    htf_fast: int = 50
    htf_slow: int = 200
    max_stop_distance: Decimal = Decimal("0.05")
    min_history_1h: int = 800
    min_history_4h: int = 200
    window_bars: int = 1000  # 1h bars kept for the 4h filter (about 250 complete 4h bars)
    interval_ms: int = HOUR_MS

    def __post_init__(self) -> None:
        for name in (
            "pullback_bars",
            "sma_period",
            "atr_period",
            "max_hold_bars",
            "htf_fast",
            "htf_slow",
            "min_history_1h",
            "min_history_4h",
            "window_bars",
            "interval_ms",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be >= 0")
        if self.htf_fast >= self.htf_slow:
            raise ValueError("htf_fast must be shorter than htf_slow")
        if self.dip_atr <= 0 or self.stop_atr_mult <= 0:
            raise ValueError("dip_atr and stop_atr_mult must be positive")
        if not Decimal(0) < self.max_stop_distance < Decimal(1):
            raise ValueError("max_stop_distance must be in (0, 1)")
        if self.window_bars < self.min_history_1h:
            raise ValueError("window_bars must cover min_history_1h")


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _sma_at(history: Sequence[Candle], end: int, period: int) -> Decimal:
    """Mean of the closes of bars ``end-period+1 .. end`` (both inclusive)."""
    return _mean([c.close for c in history[end - period + 1 : end + 1]])


def _atr_at(history: Sequence[Candle], end: int, period: int) -> Decimal:
    """Simple mean of the true ranges of bars ``end-period+1 .. end``."""
    trs: list[Decimal] = []
    for k in range(end - period + 1, end + 1):
        cur, prev = history[k], history[k - 1]
        trs.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    return _mean(trs)


def _complete_htf_closes(window: Sequence[Candle]) -> list[Decimal]:
    """Closes of the complete 4h bars in ``window``, oldest first.

    A 4h bar is complete when all four of its 1h bars are present. A partial bucket at either end
    of the window (or the bar still forming) is left out, so the filter never sees a future bar.
    """
    counts: dict[int, int] = {}
    last_close: dict[int, Decimal] = {}
    for candle in window:
        start = candle.open_time_ms - candle.open_time_ms % HTF_MS
        counts[start] = counts.get(start, 0) + 1
        last_close[start] = candle.close
    return [last_close[s] for s in sorted(counts) if counts[s] == HTF_MS // HOUR_MS]


def _htf_state(history: Sequence[Candle], p: DipBuyerParams) -> tuple[Decimal, Decimal, Decimal]:
    """(SMA50 of 4h closes, SMA200 of 4h closes, latest complete 4h close), or raise if short."""
    closes = _complete_htf_closes(history[-p.window_bars :])
    if len(closes) < p.min_history_4h:
        raise ValueError("not enough complete 4h bars")
    return _mean(closes[-p.htf_fast :]), _mean(closes[-p.htf_slow :]), closes[-1]


class DipBuyer:
    """Long-only pullback buyer: 4h uptrend, a dip below the 1h mean, then the first bounce."""

    def __init__(self, params: DipBuyerParams | None = None) -> None:
        self.params = params or DipBuyerParams()
        self.name = "dip_buyer_v0.1.0"
        self._was_in_position = False
        self._last_exit_seen_ms: int | None = None

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        p = self.params
        now_ms = history[-1].open_time_ms

        # Cooldown bookkeeping runs on every bar, including warm-up and ignored ones.
        if self._was_in_position and position is None:
            self._last_exit_seen_ms = now_ms
        self._was_in_position = position is not None

        if len(history) < p.min_history_1h:
            return None
        try:
            htf = _htf_state(history, p)
        except ValueError:
            return None

        if position is not None:
            return self._maybe_exit(history, position, htf)
        return self._maybe_enter(history, htf, now_ms)

    def _maybe_exit(
        self,
        history: Sequence[Candle],
        position: OpenPosition,
        htf: tuple[Decimal, Decimal, Decimal],
    ) -> Intent | None:
        p = self.params
        if position.side != "LONG":
            return None  # this bot never opens a short (spec section 4)
        n = len(history) - 1
        fast, slow, _ = htf
        bars_held = (history[-1].open_time_ms - position.entry_time_ms) // p.interval_ms + 1
        at_target = history[-1].close >= _sma_at(history, n, p.sma_period)
        if bars_held >= p.max_hold_bars or fast <= slow or at_target:
            return Intent("exit")
        return None

    def _maybe_enter(
        self,
        history: Sequence[Candle],
        htf: tuple[Decimal, Decimal, Decimal],
        now_ms: int,
    ) -> Intent | None:
        p = self.params
        if (
            self._last_exit_seen_ms is not None
            and now_ms - self._last_exit_seen_ms < p.cooldown_bars * p.interval_ms
        ):
            return None

        fast, slow, htf_close = htf
        if not (fast > slow and htf_close > slow):  # spec section 4, item 1
            return None

        n = len(history) - 1  # index of bar i
        close = history[-1].close
        # item 2: a real dip, the lowest close of bars i-6 .. i-1 sits 1.5 ATR below SMA20[i-1]
        sma_prev = _sma_at(history, n - 1, p.sma_period)
        atr_prev = _atr_at(history, n - 1, p.atr_period)
        lowest = min(c.close for c in history[n - p.pullback_bars : n])
        if lowest > sma_prev - p.dip_atr * atr_prev:
            return None
        # item 3: the bounce has started
        if not close > history[n - 1].close:
            return None
        # item 4: still below the mean, so we buy the dip and do not chase
        if not close < _sma_at(history, n, p.sma_period):
            return None

        atr = _atr_at(history, n, p.atr_period)
        if atr <= 0:
            return None
        distance = p.stop_atr_mult * atr
        if distance / close > p.max_stop_distance:
            return None
        return Intent("enter_long", stop_price=close - distance)
