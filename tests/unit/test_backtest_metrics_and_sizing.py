from decimal import Decimal

import pytest

from hedge_fund.backtesting.engine import run_backtest
from hedge_fund.backtesting.metrics import compute_metrics
from hedge_fund.backtesting.models import (
    BacktestConfig,
    BacktestResult,
    EquityPoint,
    InstrumentRules,
    Trade,
)
from hedge_fund.backtesting.reference import SmaCrossReference
from hedge_fund.backtesting.walk_forward import buy_and_hold, walk_forward
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.risk.position_sizing import SizingResult, size_position

HOUR = 3_600_000
T0 = 1_780_000_000_000 - (1_780_000_000_000 % HOUR)


def rules() -> InstrumentRules:
    return InstrumentRules(
        symbol="BTC-USDT",
        quantity_precision=4,
        min_quantity=Decimal("0.0001"),
        min_notional_usdt=Decimal("2"),
        maker_fee_rate=Decimal("0.0002"),
        taker_fee_rate=Decimal("0.0005"),
    )


def cfg(equity: str = "2000") -> BacktestConfig:
    return BacktestConfig(initial_equity=Decimal(equity), interval_ms=HOUR)


def sizing(**overrides: object) -> SizingResult:
    params: dict[str, object] = {
        "side": "LONG",
        "account_equity": Decimal("2000"),
        "entry_price": Decimal("100"),
        "stop_price": Decimal("98"),
        "risk_per_trade": Decimal("0.01"),
        "max_loss_multiple": Decimal("2"),
        "max_leverage": Decimal("10"),
        "slippage_rate": Decimal("0.0005"),
        "rules": rules(),
    }
    params.update(overrides)
    return size_position(**params)  # type: ignore[arg-type]


# ----------------------------------------------------------------- position sizing (plan 6.1)
def test_sizing_risks_one_percent_of_account_including_costs() -> None:
    s = sizing()
    assert s.accepted
    budget = Decimal("20")
    assert s.worst_case_loss <= budget
    assert s.worst_case_loss > budget * Decimal("0.99")


def test_sizing_caps_leverage_at_max() -> None:
    # With 1% risk and default costs the risk budget alone gives ~6.6x notional, so a 1x cap
    # is the one that binds in this test. A tiny stop distance would otherwise oversize the trade.
    s = sizing(stop_price=Decimal("99.999"), max_leverage=Decimal("1"))
    assert s.accepted
    assert s.leverage <= Decimal("1")


def test_sizing_uncapped_leverage_follows_risk_budget() -> None:
    s = sizing(stop_price=Decimal("99.999"))
    assert s.accepted and s.leverage > Decimal(1)


def test_sizing_rejects_invalid_stop_side() -> None:
    s = sizing(stop_price=Decimal("101"))  # long stop above entry
    assert not s.accepted


def test_sizing_rejects_below_minimum_notional() -> None:
    # 0.5 equity -> budget 0.005 -> notional ~0.23 USDT, below the 2 USDT minimum
    s = sizing(account_equity=Decimal("0.5"))
    assert not s.accepted
    assert "minimum" in s.reason


def test_quantity_rounds_down_to_lot_step() -> None:
    assert rules().round_down_quantity(Decimal("1.23456")) == Decimal("1.2345")


# ----------------------------------------------------------------- metrics
def _trade(net: str) -> Trade:
    return Trade(
        side="LONG",
        entry_time_ms=T0,
        exit_time_ms=T0 + HOUR,
        quantity=Decimal("1"),
        entry_price=Decimal("100"),
        exit_price=Decimal("100"),
        gross_pnl=Decimal(net),
        fees=Decimal("0"),
        funding=Decimal("0"),
        exit_reason="signal",
    )


def test_metrics_profit_factor_expectancy_and_drawdown() -> None:
    curve = [Decimal(v) for v in ("2000", "2100", "2050", "2200", "1980", "2300")]
    result = BacktestResult(config=cfg(), symbol="BTC-USDT", interval="1h")
    result.trades = [_trade("100"), _trade("-50"), _trade("100")]
    result.equity_curve = [EquityPoint(T0 + i * HOUR, v) for i, v in enumerate(curve)]
    result.bars_evaluated = len(curve)
    result.final_equity = Decimal("2300")
    m = compute_metrics(result)
    assert m.trades == 3
    assert m.profit_factor == Decimal("4")  # 200 / 50
    assert m.expectancy == Decimal("50")
    assert m.win_rate == Decimal(2) / Decimal(3)
    # peak 2200 -> trough 1980: drawdown 220 = 10%
    assert m.max_drawdown_abs == Decimal("220")
    assert m.max_drawdown == Decimal("0.1")


def test_metrics_no_trades_has_no_ratios() -> None:
    result = BacktestResult(config=cfg(), symbol="BTC-USDT", interval="1h")
    result.final_equity = Decimal("2000")
    result.equity_curve = [EquityPoint(T0, Decimal("2000"))]
    m = compute_metrics(result)
    assert m.profit_factor is None and m.expectancy is None and m.win_rate is None
    assert m.net_pnl == 0


# ----------------------------------------------------------------- benchmark and walk-forward
def _trend(n: int, start: str = "100", step: str = "1") -> list[Candle]:
    out: list[Candle] = []
    for i in range(n):
        price = Decimal(start) + Decimal(step) * i
        out.append(
            Candle(
                open_time_ms=T0 + i * HOUR,
                open=price,
                high=price + Decimal("1"),
                low=price - Decimal("1"),
                close=price,
                volume=Decimal(10),
            )
        )
    return out


def test_buy_and_hold_loses_fees_on_flat_market() -> None:
    flat = _trend(10, step="0")
    res = buy_and_hold(flat, cfg(), rules())
    assert res.final_equity < Decimal("2000")
    assert compute_metrics(res).net_return < 0


def test_buy_and_hold_gains_on_rising_market() -> None:
    res = buy_and_hold(_trend(50, step="1"), cfg(), rules())
    assert res.final_equity > Decimal("2000")


def test_walk_forward_builds_fresh_strategy_per_fold_and_no_lookahead() -> None:
    candles = _trend(400, step="0")
    made: list[int] = []

    def factory() -> SmaCrossReference:
        made.append(1)
        return SmaCrossReference(fast=5, slow=20, atr_period=5)

    summary = walk_forward(candles, factory, cfg(), rules(), folds=4, warmup_bars=30)
    assert len(made) == 4
    assert len(summary.folds) == 4
    assert sum(f.strategy.bars for f in summary.folds) == 400 - 30
    assert summary.folds[0].start_ms == candles[30].open_time_ms


def test_walk_forward_rejects_too_few_bars() -> None:
    with pytest.raises(ValueError):
        walk_forward(_trend(10), SmaCrossReference, cfg(), rules(), folds=5, warmup_bars=8)


def test_reference_strategy_trades_on_oscillating_series() -> None:
    import math

    candles = []
    for i in range(400):
        price = Decimal(str(round(100 + 10 * math.sin(i / 8), 6)))
        candles.append(
            Candle(
                open_time_ms=T0 + i * HOUR,
                open=price,
                high=price + Decimal("0.5"),
                low=price - Decimal("0.5"),
                close=price,
                volume=Decimal(10),
            )
        )
    result = run_backtest(candles, SmaCrossReference(fast=5, slow=20, atr_period=5), cfg(), rules())
    assert result.trades, "reference strategy should trade on an oscillating series"
    assert len(result.equity_curve) == 400
    assert result.final_equity == Decimal("2000") + sum(
        (t.net_pnl for t in result.trades), Decimal(0)
    )
