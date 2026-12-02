"""Out-of-sample folds and a buy-and-hold benchmark.

Method (plan section 12, step "Out-of-sample" and "Walk-forward"):
* The series is split into contiguous evaluation folds after a warm-up prefix.
* Each fold runs with a FRESH strategy instance and FRESH capital, so folds are independent.
* Parameters are fixed in advance and NOT tuned per fold. Tuning on these folds would make them
  in-sample; parameter optimisation needs a separate development period first.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from hedge_fund.backtesting.engine import Strategy, run_backtest
from hedge_fund.backtesting.metrics import Metrics, compute_metrics
from hedge_fund.backtesting.models import (
    BacktestConfig,
    BacktestResult,
    EquityPoint,
    FundingEvent,
    InstrumentRules,
    Trade,
)
from hedge_fund.exchange.bingx_rest import Candle


@dataclass(frozen=True)
class FoldResult:
    index: int
    start_ms: int
    end_ms: int
    strategy: Metrics
    benchmark_return: Decimal
    trades: tuple[Trade, ...] = ()


@dataclass(frozen=True)
class WalkForwardSummary:
    folds: tuple[FoldResult, ...]
    profitable_fraction: Decimal
    median_net_return: Decimal
    median_benchmark_return: Decimal
    beats_benchmark_fraction: Decimal
    total_trades: int


def buy_and_hold(
    candles: Sequence[Candle], config: BacktestConfig, rules: InstrumentRules
) -> BacktestResult:
    """Benchmark: one long from the first open to the last close, same fee and slippage model."""
    result = BacktestResult(config=config, symbol=rules.symbol, interval="")
    if not candles:
        result.final_equity = config.initial_equity
        return result
    first, last = candles[0], candles[-1]
    entry = first.open * (1 + config.slippage_rate)
    notional_budget = config.initial_equity / (1 + rules.taker_fee_rate)
    qty = rules.round_down_quantity(notional_budget / entry)
    entry_notional = qty * entry
    entry_fee = entry_notional * rules.taker_fee_rate
    exit_fill = last.close * (1 - config.slippage_rate)
    exit_notional = qty * exit_fill
    exit_fee = exit_notional * rules.taker_fee_rate
    final = config.initial_equity - entry_fee - exit_fee + (exit_fill - entry) * qty
    result.final_equity = final
    result.fees_total = entry_fee + exit_fee
    result.bars_evaluated = len(candles)
    result.bars_in_position = len(candles)
    result.traded_notional = entry_notional + exit_notional
    result.equity_curve = [
        EquityPoint(
            c.open_time_ms,
            config.initial_equity
            - entry_fee
            + (c.close * (1 - config.slippage_rate) - entry) * qty,
        )
        for c in candles
    ]
    return result


def _slice_funding(
    funding: Sequence[FundingEvent], start_ms: int, end_ms: int
) -> list[FundingEvent]:
    return [f for f in funding if start_ms <= f.time_ms < end_ms]


def walk_forward(
    candles: Sequence[Candle],
    strategy_factory: Callable[[], Strategy],
    config: BacktestConfig,
    rules: InstrumentRules,
    *,
    folds: int,
    warmup_bars: int,
    funding: Sequence[FundingEvent] = (),
) -> WalkForwardSummary:
    if folds < 1:
        raise ValueError("folds must be >= 1")
    if warmup_bars < 0:
        raise ValueError("warmup_bars must be >= 0")
    evaluable = len(candles) - warmup_bars
    if evaluable < folds:
        raise ValueError("not enough bars for the requested number of folds")

    fold_len = evaluable // folds
    results: list[FoldResult] = []
    for k in range(folds):
        eval_start = warmup_bars + k * fold_len
        eval_end = len(candles) if k == folds - 1 else eval_start + fold_len
        window = candles[eval_start - warmup_bars : eval_end]
        start_ms = window[warmup_bars].open_time_ms
        end_ms = window[-1].open_time_ms + config.interval_ms
        run = run_backtest(
            window,
            strategy_factory(),
            config,
            rules,
            funding=_slice_funding(funding, window[0].open_time_ms, end_ms),
            evaluate_from_index=warmup_bars,
        )
        eval_bars = candles[eval_start:eval_end]
        bench = buy_and_hold(eval_bars, config, rules)
        bench_ret = (bench.final_equity - config.initial_equity) / config.initial_equity
        results.append(
            FoldResult(
                index=k,
                start_ms=start_ms,
                end_ms=end_ms,
                strategy=compute_metrics(run),
                benchmark_return=bench_ret,
                trades=tuple(run.trades),
            )
        )

    returns = [f.strategy.net_return for f in results]
    bench_returns = [f.benchmark_return for f in results]
    profitable = sum(1 for r in returns if r > 0)
    beats = sum(1 for s, b in zip(returns, bench_returns, strict=True) if s > b)
    return WalkForwardSummary(
        folds=tuple(results),
        profitable_fraction=Decimal(profitable) / Decimal(len(results)),
        median_net_return=Decimal(str(median(returns))),
        median_benchmark_return=Decimal(str(median(bench_returns))),
        beats_benchmark_fraction=Decimal(beats) / Decimal(len(results)),
        total_trades=sum(f.strategy.trades for f in results),
    )
