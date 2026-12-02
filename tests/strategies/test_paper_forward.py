"""scripts/paper_forward.py: forward accounting rules, tested with a fake store and a fake engine.

The rules under test: only trades entered at or after the forward start count, a trade still open at
the last bar is not counted (the engine closes it internally with reason "end_of_data"), and a
gapped series is refused rather than guessed.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from hedge_fund.backtesting.models import Trade
from hedge_fund.exchange.bingx_rest import Candle

ROOT = Path(__file__).resolve().parents[2]
HOUR = 3_600_000
D = Decimal


@pytest.fixture(scope="module")
def paper() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "paper_forward", ROOT / "scripts" / "paper_forward.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["paper_forward"] = module
    spec.loader.exec_module(module)
    return module


class FakeRepo:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def load(self, symbol: str, interval: str, *args: Any, **kwargs: Any) -> list[Candle]:
        return list(self._candles)


def bars(start_ms: int, n: int) -> list[Candle]:
    return [Candle(start_ms + i * HOUR, D(100), D(101), D(99), D(100), D(1)) for i in range(n)]


def trade(entry_ms: int, reason: str, net: str) -> Trade:
    return Trade(
        side="LONG",
        entry_time_ms=entry_ms,
        exit_time_ms=entry_ms + HOUR,
        quantity=D("0.1"),
        entry_price=D(100),
        exit_price=D(101),
        gross_pnl=D(net),
        fees=D(0),
        funding=D(0),
        exit_reason=reason,  # type: ignore[arg-type]
    )


def fake_client() -> SimpleNamespace:
    return SimpleNamespace(funding_history=lambda *args, **kwargs: [])


def test_only_closed_trades_entered_after_the_forward_start_are_counted(
    paper: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = paper.FORWARD_START_MS
    before = start - 10 * HOUR
    trades = [
        trade(before, "signal", "5"),  # entered before the forward start: not counted
        trade(start + HOUR, "signal", "3"),  # counted
        trade(start + 2 * HOUR, "stop", "-1"),  # counted
        trade(start + 3 * HOUR, "end_of_data", "9"),  # still open at the last bar: not counted
    ]
    fake = SimpleNamespace(trades=trades)
    monkeypatch.setattr(paper, "run_backtest", lambda *a, **k: fake)
    candles = bars(start - 900 * HOUR, 1000)
    record, nets = paper.run_bot(
        "dip_buyer", "BTC-USDT", FakeRepo(candles), fake_client(), None, start + 10 * HOUR
    )  # type: ignore[arg-type]
    assert nets == [D(3), D(-1)]
    assert record["summary"]["trades"] == 2
    assert record["summary"]["net_pnl"] == "2"
    assert len(record["open_at_last_bar"]) == 1
    assert record["open_at_last_bar"][0]["entry_price"] == "100"


def test_a_gapped_series_is_refused_not_guessed(
    paper: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise ValueError("candles must be contiguous (no gaps)")

    monkeypatch.setattr(paper, "run_backtest", refuse)
    candles = bars(paper.FORWARD_START_MS - 900 * HOUR, 1000)
    record, nets = paper.run_bot(
        "dip_buyer", "BTC-USDT", FakeRepo(candles), fake_client(), None, paper.FORWARD_START_MS
    )  # type: ignore[arg-type]
    assert nets == []
    assert record["status"].startswith("refused")


def test_no_forward_bars_yet_counts_nothing(paper: ModuleType) -> None:
    candles = bars(paper.FORWARD_START_MS - 2000 * HOUR, 1000)  # all before the start
    record, nets = paper.run_bot(
        "dip_buyer", "BTC-USDT", FakeRepo(candles), fake_client(), None, paper.FORWARD_START_MS
    )  # type: ignore[arg-type]
    assert nets == []
    assert record["status"] == "no forward bars yet"


def test_summary_profit_factor_and_ex_best_trade(paper: ModuleType) -> None:
    summary = paper._summary([D(4), D(-1), D(-1), D(2)])
    assert summary["trades"] == 4
    assert summary["net_pnl"] == "4"
    assert summary["profit_factor"] == "3"
    assert summary["net_pnl_without_best_trade"] == "0"


def test_the_forward_window_matches_the_registered_dates(paper: ModuleType) -> None:
    assert paper.FORWARD_START_MS == 1_796_256_000_000  # 2026-12-03 00:00 UTC
    assert paper.FORWARD_END_MS - paper.FORWARD_START_MS == 182 * 86_400_000  # 26 weeks
