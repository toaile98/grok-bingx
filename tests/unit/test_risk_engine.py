from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.config.models import RiskFile, RiskParams
from hedge_fund.portfolio.ledger import ClosedTrade, PortfolioLedger
from hedge_fund.risk.engine import Decision, EntryProposal, ExitProposal, RiskEngine
from hedge_fund.risk.state import DAY_MS, RiskState

D = Decimal
T = 1_700_000_000_000 - (1_700_000_000_000 % DAY_MS)  # start of a UTC day
BOTS = ["a", "b", "c", "d", "e"]
RULES = InstrumentRules("BTC-USDT", 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))


def params() -> RiskParams:
    # The engine's arithmetic is tested with fixed numbers (1% risk, 10x), not with the production
    # config, which the owner tightens over time (see tests/safety/test_risk_config_ratchet.py).
    raw = yaml.safe_load(Path("config/risk.yaml").read_text(encoding="utf-8"))
    raw["risk"].update(
        risk_per_trade=0.01,
        risk_per_trade_config_max=0.05,
        hard_max_risk_per_trade=0.10,
        max_leverage=10,
    )
    return RiskFile.model_validate(raw).risk


def build(known: bool = True) -> tuple[RiskEngine, PortfolioLedger, RiskState]:
    ledger = PortfolioLedger({b: D(2000) for b in BOTS})
    state = RiskState(params())
    state.set_exchange_state_known(known)
    engine = RiskEngine(params(), ledger, state, slippage_rate=D("0.0005"))
    state.update(T, ledger, {})
    return engine, ledger, state


def entry(
    sid: str = "a",
    symbol: str = "BTC-USDT",
    side: str = "LONG",
    price: str = "100",
    stop: str | None = "97",
    time_ms: int = T,
) -> EntryProposal:
    return EntryProposal(
        sid,
        symbol,
        side,  # type: ignore[arg-type]
        D(price),
        None if stop is None else D(stop),
        time_ms,
    )


def hold(
    ledger: PortfolioLedger, sid: str, symbol: str, qty: str, price: str = "100", stop: str = "90"
) -> None:
    quantity = D(qty)
    stop_price = D(stop)
    ledger.apply_fill(
        sid, symbol, quantity, D(price), D(0), T, stop_price=stop_price, risk_budget=D(20)
    )


def failed(decision: Decision) -> set[str]:
    return {c.name for c in decision.checks if not c.passed}


def test_healthy_entry_is_approved_with_derived_size() -> None:
    engine, _, _ = build()
    decision = engine.evaluate_entry(entry(), RULES, {})
    assert decision.approved, decision.reasons
    assert decision.quantity == D("6.3492")  # 20 / (3 + 100 * (2 * 0.0005 + 0.0005))
    assert decision.leverage == decision.notional / D(2000) < D(1)
    assert decision.worst_case_loss <= D(20) * 2
    assert decision.risk_budget == D(20)
    assert all(c.passed for c in decision.checks)


def test_unknown_exchange_state_blocks_entries_by_default() -> None:
    engine, _, _ = build(known=False)
    assert failed(engine.evaluate_entry(entry(), RULES, {})) == {"exchange_state_known"}


def test_entry_needs_a_stop_on_the_loss_side() -> None:
    engine, _, _ = build()
    assert "stop_present" in failed(engine.evaluate_entry(entry(stop=None), RULES, {}))
    assert "stop_on_loss_side" in failed(engine.evaluate_entry(entry(stop="103"), RULES, {}))
    short = entry(side="SHORT", stop="97")
    assert "stop_on_loss_side" in failed(engine.evaluate_entry(short, RULES, {}))


def test_unknown_bot_missing_rules_and_bad_price_are_rejected() -> None:
    engine, _, _ = build()
    assert "known_bot" in failed(engine.evaluate_entry(entry(sid="zzz"), RULES, {}))
    assert "instrument_rules" in failed(engine.evaluate_entry(entry(), None, {}))
    assert "reference_price_positive" in failed(engine.evaluate_entry(entry(price="0"), RULES, {}))


def test_no_pyramiding_and_position_count_limit() -> None:
    engine, ledger, _ = build()
    hold(ledger, "a", "BTC-USDT", "1")
    marks = {"BTC-USDT": D(100), "ETH-USDT": D(100), "SOL-USDT": D(100)}
    assert "no_pyramiding" in failed(engine.evaluate_entry(entry(), RULES, marks))
    hold(ledger, "a", "ETH-USDT", "1")
    assert "max_positions_per_bot" in failed(
        engine.evaluate_entry(entry(symbol="SOL-USDT"), RULES, marks)
    )


def test_missing_mark_for_a_held_symbol_fails_closed() -> None:
    engine, ledger, _ = build()
    hold(ledger, "b", "ETH-USDT", "1")
    decision = engine.evaluate_entry(entry(), RULES, {})
    assert not decision.approved and failed(decision) == {"engine_error"}


def test_portfolio_gross_cap_reduces_quantity() -> None:
    engine, ledger, _ = build()
    # four bots hold 12,400 each (two long, two short: net 0); gross 49,600 of 50,000 allowed
    marks = {f"S{i}-USDT": D(100) for i in range(4)}
    for i, sid in enumerate(["b", "c", "d", "e"]):
        long = i % 2 == 0
        hold(
            ledger,
            sid,
            f"S{i}-USDT",
            "124" if long else "-124",
            stop="90" if long else "110",
        )
    decision = engine.evaluate_entry(entry(), RULES, marks)
    assert decision.approved
    assert decision.quantity == D(4)  # room 400 / price 100
    assert any("reduced" in c.detail for c in decision.checks)
    assert decision.risk_budget < D(20)
    assert decision.worst_case_loss < D(20)


def test_cap_leaving_less_than_a_minimum_order_rejects() -> None:
    engine, ledger, _ = build()
    marks = {f"S{i}-USDT": D(100) for i in range(4)}
    quantities = ["124", "-124", "124", "-127.99"]
    for i, sid in enumerate(["b", "c", "d", "e"]):
        hold(
            ledger,
            sid,
            f"S{i}-USDT",
            quantities[i],
            stop="90" if D(quantities[i]) > 0 else "110",
        )
    decision = engine.evaluate_entry(entry(), RULES, marks)
    assert not decision.approved and failed(decision) == {"exposure_caps"}


def test_net_cap_applies_by_direction() -> None:
    engine, ledger, _ = build()
    # net long 29,400 of 30,000 allowed: a further long is cut to 600, a short is not
    marks = {f"S{i}-USDT": D(100) for i in range(2)}
    hold(ledger, "b", "S0-USDT", "147")
    hold(ledger, "c", "S1-USDT", "147")
    long_decision = engine.evaluate_entry(entry(), RULES, marks)
    assert long_decision.approved and long_decision.quantity == D(6)
    short_decision = engine.evaluate_entry(entry(side="SHORT", stop="103"), RULES, marks)
    assert short_decision.approved and short_decision.quantity == D("6.3492")


def test_symbol_concentration_counts_both_directions() -> None:
    engine, ledger, _ = build()
    # 2.0 x 10,000 = 20,000 allowed per symbol; two bots hold 9,950 each in opposite directions
    marks = {"BTC-USDT": D(100)}
    hold(ledger, "b", "BTC-USDT", "99.5")
    hold(ledger, "c", "BTC-USDT", "-99.5", stop="110")
    decision = engine.evaluate_entry(entry(), RULES, marks)
    assert decision.approved
    assert decision.quantity == D(1)  # 20,000 - 19,900 = 100 of room


def test_daily_loss_halt_blocks_entries_until_the_next_day_and_pauses_the_bot() -> None:
    engine, ledger, state = build()
    marks = {"BTC-USDT": D(90)}
    hold(ledger, "a", "BTC-USDT", "35")
    ledger.apply_fill("a", "BTC-USDT", D(-35), D(90), D(0), T + 1000)  # realized -350 (3.5%)
    blocked = engine.evaluate_entry(entry(sid="b", time_ms=T + 2000), RULES, marks)
    assert "daily_loss_halt_off" in failed(blocked)
    assert not state.kill_switch_active
    assert "a" in state.paused  # bot drawdown 17.5% > 8%
    kinds = {e.kind for e in state.events}
    assert {"daily_loss_halt", "bot_paused"} <= kinds
    next_day = engine.evaluate_entry(entry(sid="b", time_ms=T + DAY_MS + 1), RULES, marks)
    assert next_day.approved, next_day.reasons
    assert "a" in state.paused  # a pause never expires by itself
    paused_bot = engine.evaluate_entry(entry(sid="a", time_ms=T + DAY_MS + 2), RULES, marks)
    assert "bot_not_paused" in failed(paused_bot)


def test_portfolio_drawdown_activates_the_kill_switch_until_manual_resume() -> None:
    engine, ledger, state = build()
    marks = {"BTC-USDT": D(90)}
    hold(ledger, "a", "BTC-USDT", "160")
    ledger.apply_fill("a", "BTC-USDT", D(-160), D(90), D(0), T + 1000)  # realized -1600 (16%)
    decision = engine.evaluate_entry(entry(sid="b", time_ms=T + DAY_MS + 5), RULES, marks)
    assert "kill_switch_off" in failed(decision)
    assert state.kill_switch_active
    with pytest.raises(ValueError):
        state.resume_kill_switch(
            operator=" ", reason="x", current_equity=ledger.equity(marks), now_ms=T
        )
    state.resume_kill_switch(
        operator="owner", reason="reviewed", current_equity=ledger.equity(marks), now_ms=T + DAY_MS
    )
    assert not state.kill_switch_active
    state.resume_bot(
        "a",
        operator="owner",
        reason="reviewed",
        current_equity=ledger.account("a").equity(marks),
        now_ms=T + DAY_MS,
    )
    ok = engine.evaluate_entry(entry(sid="b", time_ms=T + DAY_MS + 10), RULES, marks)
    assert ok.approved, ok.reasons  # not re-blocked: high-water marks were reset by the operator


def test_resuming_something_that_is_not_stopped_is_an_error() -> None:
    _, ledger, state = build()
    with pytest.raises(ValueError):
        state.resume_bot("a", operator="o", reason="r", current_equity=D(1), now_ms=T)
    with pytest.raises(ValueError):
        state.resume_kill_switch(operator="o", reason="r", current_equity=D(1), now_ms=T)


def closed(net: str, budget: str = "20") -> ClosedTrade:
    return ClosedTrade(
        "a",
        "BTC-USDT",
        "LONG",
        D(1),
        D(100),
        D(90),
        T,
        T + 1,
        D(net),
        D(0),
        D(0),
        D(budget),
        "stop",
    )


def test_realized_loss_above_twice_the_budget_is_a_risk_event() -> None:
    _, _, state = build()
    assert state.on_trade_closed(closed("-40"), T) is None  # exactly 200%: allowed
    assert state.on_trade_closed(closed("10"), T) is None
    event = state.on_trade_closed(closed("-40.01"), T)
    assert event is not None and event.kind == "max_loss_exceeded"
    assert "a" in state.paused


def test_exchange_stop_trigger_pauses_every_bot_involved() -> None:
    _, _, state = build()
    events = state.on_exchange_stop([closed("-5")], T)
    assert [e.kind for e in events] == ["exchange_stop_triggered"]
    assert "a" in state.paused


def test_exits_are_reduce_only_and_never_blocked_by_stops_on_trading() -> None:
    engine, ledger, state = build(known=False)
    state.kill_switch_active = True
    state.paused["a"] = "test"
    hold(ledger, "a", "BTC-USDT", "5")
    full = engine.evaluate_exit(ExitProposal("a", "BTC-USDT"))
    assert full.approved and full.quantity == D(5)
    part = engine.evaluate_exit(ExitProposal("a", "BTC-USDT", D(2)))
    assert part.approved and part.quantity == D(2)
    assert not engine.evaluate_exit(ExitProposal("a", "BTC-USDT", D(6))).approved
    assert not engine.evaluate_exit(ExitProposal("a", "BTC-USDT", D(0))).approved
    assert not engine.evaluate_exit(ExitProposal("b", "BTC-USDT")).approved  # not b's position
    assert not engine.evaluate_exit(ExitProposal("zzz", "BTC-USDT")).approved


def test_config_ceiling_is_still_enforced_by_the_model() -> None:
    raw = yaml.safe_load(Path("config/risk.yaml").read_text(encoding="utf-8"))
    raw["risk"]["risk_per_trade"] = 0.06
    with pytest.raises(ValueError):
        RiskFile.model_validate(raw)
