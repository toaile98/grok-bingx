"""Signal Validator: deterministic, structural checks before the Risk Engine sees a signal.

It decides nothing about size or exposure (that is the Risk Engine's job). It only refuses signals
that should never reach it: a bot that is not enabled, a symbol outside the allowed set, a missing
or misplaced stop, a stale or future-dated decision, or a repeat of a decision already handled.
Every failing check is reported, not only the first.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from hedge_fund.config.models import AppConfig
from hedge_fund.signals.models import Signal

VALID_ACTIONS = ("enter_long", "enter_short", "exit")


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    reasons: tuple[str, ...] = ()


def enabled_bot_ids(config: AppConfig) -> frozenset[str]:
    """Bots whose YAML says ``enabled: true``. With the current repository this set is empty."""
    return frozenset(bot_id for bot_id, bot in config.bots.items() if bot.enabled)


class SignalValidator:
    def __init__(
        self,
        *,
        enabled_bots: Collection[str],
        allowed_symbols: Collection[str],
        max_age_ms: int,
    ) -> None:
        if max_age_ms <= 0:
            raise ValueError("max_age_ms must be positive")
        self._enabled = frozenset(enabled_bots)
        self._symbols = frozenset(allowed_symbols)
        self._max_age_ms = max_age_ms

    def validate(self, signal: Signal, now_ms: int, *, already_handled: bool) -> ValidationResult:
        reasons: list[str] = []
        if signal.bot_id not in self._enabled:
            reasons.append(f"bot {signal.bot_id} is not enabled")
        if signal.symbol not in self._symbols:
            reasons.append(f"symbol {signal.symbol} is not allowed")
        if signal.action not in VALID_ACTIONS:
            reasons.append(f"unknown action {signal.action}")
        if signal.reference_price <= 0:
            reasons.append("reference price must be positive")
        if signal.action in ("enter_long", "enter_short"):
            reasons.extend(self._entry_stop_reasons(signal))
        age = now_ms - signal.bar_close_ms
        if age < 0:
            reasons.append("signal is dated in the future")
        elif age > self._max_age_ms:
            reasons.append(f"signal is stale ({age} ms old, limit {self._max_age_ms} ms)")
        if already_handled:
            reasons.append("signal was already handled")
        return ValidationResult(not reasons, tuple(reasons))

    @staticmethod
    def _entry_stop_reasons(signal: Signal) -> list[str]:
        if signal.stop_price is None:
            return ["an entry needs a stop price"]
        if signal.reference_price <= 0:
            return []
        long_side = signal.action == "enter_long"
        on_loss_side = (
            signal.stop_price < signal.reference_price
            if long_side
            else signal.stop_price > signal.reference_price
        )
        return [] if on_loss_side else ["stop is not on the loss side of the entry"]
