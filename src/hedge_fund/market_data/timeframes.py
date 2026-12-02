"""Supported candle intervals and their durations.

Intervals are the BingX kline interval strings. Only intervals listed here are accepted;
anything else is rejected rather than guessed.
"""

from __future__ import annotations

import re

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS

TIMEFRAME_MS: dict[str, int] = {
    "1m": MINUTE_MS,
    "5m": 5 * MINUTE_MS,
    "15m": 15 * MINUTE_MS,
    "30m": 30 * MINUTE_MS,
    "1h": HOUR_MS,
    "4h": 4 * HOUR_MS,
    "1d": DAY_MS,
}

# USDT-M perpetual symbols, e.g. BTC-USDT. Upper-case, hyphen, quote asset USDT.
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,15}-USDT$")


def interval_ms(interval: str) -> int:
    try:
        return TIMEFRAME_MS[interval]
    except KeyError as exc:
        raise ValueError(
            f"unsupported interval {interval!r}; allowed: {sorted(TIMEFRAME_MS)}"
        ) from exc


def validate_symbol(symbol: str) -> str:
    if not _SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol {symbol!r}; expected form like BTC-USDT")
    return symbol
