from decimal import Decimal

from hedge_fund.backtesting.acceptance import evaluate_acceptance, pool
from hedge_fund.backtesting.metrics import Metrics
from hedge_fund.backtesting.models import Trade
from hedge_fund.backtesting.walk_forward import FoldResult, WalkForwardSummary

D = Decimal


def trade(net: str) -> Trade:
    pnl = D(net)
    return Trade("LONG", 0, 1, D(1), D(100), D(100), pnl, D(0), D(0), "signal")


def metrics(net_pnl: str, drawdown: str, trades: int) -> Metrics:
    pnl = D(net_pnl)
    return Metrics(
        bars=100,
        trades=trades,
        net_pnl=pnl,
        net_return=pnl / D(2000),
        fees_total=D(0),
        funding_total=D(0),
        win_rate=None,
        profit_factor=None,
        expectancy=None,
        avg_win=None,
        avg_loss=None,
        max_drawdown=D(drawdown),
        max_drawdown_abs=D(0),
        recovery_factor=None,
        sharpe=None,
        sortino=None,
        exposure=D(0),
        turnover=D(0),
        rejected_entries=0,
    )


def fold(index: int, nets: list[str], drawdown: str = "0.02") -> FoldResult:
    total = sum((D(n) for n in nets), D(0))
    return FoldResult(
        index=index,
        start_ms=0,
        end_ms=1,
        strategy=metrics(str(total), drawdown, len(nets)),
        benchmark_return=D(0),
        trades=tuple(trade(n) for n in nets),
    )


def summary(*folds: FoldResult) -> WalkForwardSummary:
    return WalkForwardSummary(
        folds=tuple(folds),
        profitable_fraction=D(0),
        median_net_return=D(0),
        median_benchmark_return=D(0),
        beats_benchmark_fraction=D(0),
        total_trades=sum(f.strategy.trades for f in folds),
    )


# Per fold: wins 245, losses 160 -> profit factor about 1.53, net +85.
GOOD_NETS = ["70", "-20", "-20", "60", "-20", "-20", "50", "-20", "-20", "65", "-20", "-20"]


def good() -> list[WalkForwardSummary]:
    return [summary(fold(0, GOOD_NETS), fold(1, GOOD_NETS), fold(2, GOOD_NETS))]


def by_id(checks: list) -> dict:  # type: ignore[type-arg]
    return {c.id: c for c in checks}


def test_all_criteria_pass_on_a_healthy_result() -> None:
    checks = evaluate_acceptance(good(), good(), good())
    assert all(c.passed for c in checks), [c for c in checks if not c.passed]
    assert [c.id for c in checks] == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]


def test_too_few_trades_fails_a1() -> None:
    few = [summary(fold(0, ["50", "-10"]))]
    assert not by_id(evaluate_acceptance(few, few, few))["A1"].passed


def test_negative_pnl_fails_a2() -> None:
    bad = [summary(fold(0, ["-50"] * 40))]
    assert not by_id(evaluate_acceptance(bad, bad, bad))["A2"].passed


def test_low_profit_factor_fails_a3() -> None:
    nets = ["22", "-20"] * 20  # profit factor 1.1, net positive
    s = [summary(fold(0, nets))]
    result = by_id(evaluate_acceptance(s, s, s))
    assert result["A2"].passed
    assert not result["A3"].passed


def test_unprofitable_fold_majority_fails_a4() -> None:
    folds = [
        fold(0, ["500"] + ["-1"] * 10),
        fold(1, ["-30"] * 10),
        fold(2, ["-30"] * 10),
        fold(3, ["-30"] * 10),
    ]
    s = [summary(*folds)]
    assert not by_id(evaluate_acceptance(s, s, s))["A4"].passed


def test_drawdown_above_eight_percent_fails_a5() -> None:
    s = [summary(fold(0, GOOD_NETS, drawdown="0.09"), fold(1, GOOD_NETS), fold(2, GOOD_NETS))]
    assert not by_id(evaluate_acceptance(s, good(), good()))["A5"].passed


def test_single_lucky_trade_fails_a6() -> None:
    nets = ["1000"] + ["-10"] * 40
    s = [summary(fold(0, nets))]
    result = by_id(evaluate_acceptance(s, s, s))
    assert result["A2"].passed
    assert not result["A6"].passed


def test_stress_scenarios_are_judged_on_their_own_runs() -> None:
    losing = [summary(fold(0, ["-20"] * 40))]
    result = by_id(evaluate_acceptance(good(), losing, good()))
    assert result["A2"].passed and not result["A7"].passed and result["A8"].passed
    result = by_id(evaluate_acceptance(good(), good(), losing))
    assert result["A7"].passed and not result["A8"].passed


def test_no_trades_never_passes() -> None:
    empty = [summary(fold(0, []))]
    result = by_id(evaluate_acceptance(empty, empty, empty))
    assert not result["A1"].passed and not result["A3"].passed and not result["A6"].passed


def test_pool_without_losses_reports_no_profit_factor() -> None:
    pooled = pool([summary(fold(0, ["10", "20"]))])
    assert pooled.profit_factor is None and pooled.net_pnl == D(30)
