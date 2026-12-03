"""Signal path end to end on the simulated exchange: validator, Risk Engine, Order Manager."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from hedge_fund.backtesting.models import InstrumentRules, Intent, OpenPosition
from hedge_fund.config.loader import load_config
from hedge_fund.config.models import RiskFile, RiskParams
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.execution.order_manager import OrderManager
from hedge_fund.execution.simulator import SimulatedExchange
from hedge_fund.execution.states import OrderState
from hedge_fund.execution.store import OrderStore
from hedge_fund.portfolio.ledger import PortfolioLedger
from hedge_fund.risk.engine import EntryProposal, RiskEngine
from hedge_fund.risk.state import RiskState
from hedge_fund.signals import (
    BotRunner,
    PipelineResult,
    Signal,
    SignalPipeline,
    SignalValidator,
    enabled_bot_ids,
    open_position_view,
)

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
S = "BTC-USDT"
T = 1_700_000_000_000
HOUR = 3_600_000
RULES = InstrumentRules(S, 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))
MARKS = {S: D(100)}
NOW = T + 5_000  # the pipeline clock: five seconds after the bar closed


class Clock:
    def __init__(self) -> None:
        self.now = T

    def __call__(self) -> int:
        self.now += 10
        return self.now


class Now:
    """The pipeline clock; tests move it by setting ``ms``."""

    def __init__(self) -> None:
        self.ms = NOW

    def __call__(self) -> int:
        return self.ms


@dataclass
class Env:
    pipeline: SignalPipeline
    manager: OrderManager
    ledger: PortfolioLedger
    state: RiskState
    risk: RiskEngine
    sim: SimulatedExchange
    store: OrderStore
    now: Now


def risk_params() -> RiskParams:
    raw = yaml.safe_load((ROOT / "config" / "risk.yaml").read_text(encoding="utf-8"))
    return RiskFile.model_validate(raw).risk


def make_env(tmp_path: Path, *, known: bool = True, enabled: tuple[str, ...] = ("a",)) -> Env:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'orders.db').as_posix()}")
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    ledger = PortfolioLedger({"a": D(2000), "b": D(2000)})
    state = RiskState(risk_params())
    state.set_exchange_state_known(known)
    state.update(T, ledger, {})
    risk = RiskEngine(risk_params(), ledger, state, slippage_rate=D("0.0005"))
    sim = SimulatedExchange()
    sim.set_price(S, D(100))
    manager = OrderManager(
        ledger=ledger,
        risk_state=state,
        gateway=sim,
        store=store,
        rules={S: RULES},
        slippage_rate=D("0.0005"),
        clock_ms=Clock(),
    )
    validator = SignalValidator(enabled_bots=enabled, allowed_symbols=[S], max_age_ms=60_000)
    now = Now()
    pipeline = SignalPipeline(validator=validator, risk=risk, manager=manager, clock_ms=now)
    return Env(pipeline, manager, ledger, state, risk, sim, store, now)


def run(env: Env, signal: Signal, marks: dict[str, Decimal] = MARKS) -> PipelineResult:
    """Process a signal at a time five seconds after its bar closed (never stale, never future)."""
    env.now.ms = signal.bar_close_ms + 5_000
    return env.pipeline.process(signal, marks)


def entry(
    bot: str = "a",
    *,
    bar_close_ms: int = T,
    action: str = "enter_long",
    stop: str | None = "97",
    price: str = "100",
    symbol: str = S,
) -> Signal:
    return Signal(
        bot_id=bot,
        symbol=symbol,
        action=action,  # type: ignore[arg-type]
        bar_close_ms=bar_close_ms,
        reference_price=D(price),
        stop_price=None if stop is None else D(stop),
        created_ms=NOW,
    )


def audit(env: Env) -> list[str]:
    return env.store.system_event_messages("signal")


# ------------------------------------------------------------------------------- the happy path
def test_an_entry_signal_becomes_one_filled_order_and_a_ledger_position(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry(), MARKS)
    assert result.outcome == "ORDERED"
    assert result.order_state is OrderState.FILLED
    assert result.client_order_id is not None
    assert S in env.ledger.account("a").positions
    assert env.ledger.account("a").positions[S].side == "LONG"
    assert env.sim.positions[S] > 0


def test_every_outcome_is_audited_with_the_signal_id_and_the_order_id(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry(), MARKS)
    (line,) = audit(env)
    assert line.startswith(f"signal_id={result.signal_id} outcome=ORDERED order=")
    assert result.client_order_id in line


def test_the_signal_id_is_deterministic_and_changes_with_the_bar() -> None:
    assert entry().signal_id == f"a|{S}|{T}|enter_long"
    assert entry().signal_id == entry().signal_id
    assert entry(bar_close_ms=T + HOUR).signal_id != entry().signal_id


# --------------------------------------------------------------------------- the validator gate
def test_a_bot_that_is_not_enabled_cannot_trade_and_no_order_reaches_the_exchange(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry("b"), MARKS)
    assert result.outcome == "REJECTED_VALIDATION"
    assert "bot b is not enabled" in result.reasons
    assert env.sim.orders == {}
    assert env.sim.positions == {}


def test_a_symbol_outside_the_allowed_set_is_refused(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry(symbol="DOGE-USDT"), {"DOGE-USDT": D(100)})
    assert result.outcome == "REJECTED_VALIDATION"
    assert any("not allowed" in r for r in result.reasons)


def test_a_stale_or_future_dated_signal_is_refused(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    stale = env.pipeline.process(entry(bar_close_ms=NOW - 61_000), MARKS)
    future = env.pipeline.process(entry(bar_close_ms=NOW + 1), MARKS)
    assert stale.outcome == "REJECTED_VALIDATION" and "stale" in stale.reasons[0]
    assert future.outcome == "REJECTED_VALIDATION" and "future" in future.reasons[0]
    assert env.sim.orders == {}


def test_an_entry_without_a_stop_or_with_the_stop_on_the_wrong_side_is_refused(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    no_stop = env.pipeline.process(entry(stop=None), MARKS)
    wrong_side = env.pipeline.process(entry(bar_close_ms=T + 1, stop="103"), MARKS)
    short_wrong = env.pipeline.process(
        entry(bar_close_ms=T + 2, action="enter_short", stop="97"), MARKS
    )
    assert "an entry needs a stop price" in no_stop.reasons
    assert "stop is not on the loss side of the entry" in wrong_side.reasons
    assert "stop is not on the loss side of the entry" in short_wrong.reasons
    assert env.sim.orders == {}


def test_a_signal_without_a_mark_price_is_refused(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry(), {})
    assert result.outcome == "REJECTED_VALIDATION"
    assert result.reasons == (f"no mark price for {S}",)


def test_all_failing_checks_are_reported_not_only_the_first(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry("b", stop=None, bar_close_ms=NOW - 61_000), MARKS)
    assert len(result.reasons) == 3


# ----------------------------------------------------------------------------- idempotency
def test_a_repeated_signal_never_becomes_a_second_order(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    first = env.pipeline.process(entry(), MARKS)
    second = env.pipeline.process(entry(), MARKS)
    assert first.outcome == "ORDERED"
    assert second.outcome == "DUPLICATE"
    assert len(env.sim.orders) == 1


def test_a_restart_does_not_replay_a_handled_signal(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.pipeline.process(entry(), MARKS)
    restarted = SignalPipeline(
        validator=SignalValidator(enabled_bots=["a"], allowed_symbols=[S], max_age_ms=60_000),
        risk=env.risk,
        manager=env.manager,
        clock_ms=lambda: NOW,
    )
    assert restarted.process(entry(), MARKS).outcome == "DUPLICATE"
    assert len(env.sim.orders) == 1


def test_a_rejected_signal_is_also_remembered(tmp_path: Path) -> None:
    env = make_env(tmp_path, known=False)
    first = env.pipeline.process(entry(), MARKS)
    env.state.set_exchange_state_known(True)
    second = env.pipeline.process(entry(), MARKS)
    assert first.outcome == "REJECTED_RISK"
    assert second.outcome == "DUPLICATE"
    assert env.sim.orders == {}


# ------------------------------------------------------------------------ the Risk Engine gate
def test_unknown_exchange_state_blocks_the_order_through_the_risk_engine(tmp_path: Path) -> None:
    env = make_env(tmp_path, known=False)
    result = env.pipeline.process(entry(), MARKS)
    assert result.outcome == "REJECTED_RISK"
    assert "exchange state is unknown" in result.reasons
    assert env.sim.orders == {}


def test_an_active_kill_switch_blocks_entries(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.state.activate_kill_switch("test", T)
    result = env.pipeline.process(entry(), MARKS)
    assert result.outcome == "REJECTED_RISK"
    assert env.sim.orders == {}


def test_a_second_entry_for_a_held_symbol_is_refused_by_the_risk_engine(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.pipeline.process(entry(), MARKS)
    again = run(env, entry(bar_close_ms=T + HOUR))
    assert again.outcome == "REJECTED_RISK"
    assert len(env.sim.orders) == 1


def test_the_size_comes_from_the_risk_engine_not_from_the_signal(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.pipeline.process(entry(), MARKS)
    quantity = env.ledger.account("a").positions[S].quantity
    # bot "b" has an equal account and an empty book: its proposal gives the size the engine allows
    expected = env.risk.evaluate_entry(
        EntryProposal("b", S, "LONG", D(100), D(97), T), RULES, MARKS
    ).quantity
    assert quantity > 0
    assert quantity == expected


# ---------------------------------------------------------------------------------------- exits
def test_an_exit_signal_closes_the_position_and_returns_the_trade(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.pipeline.process(entry(), MARKS)
    result = run(env, entry(action="exit", stop=None, bar_close_ms=T + HOUR))
    assert result.outcome == "ORDERED"
    assert len(result.closed_trades) == 1
    assert S not in env.ledger.account("a").positions
    assert env.sim.positions.get(S, D(0)) == 0


def test_an_exit_without_a_position_is_refused_by_the_risk_engine(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.pipeline.process(entry(action="exit", stop=None), MARKS)
    assert result.outcome == "REJECTED_RISK"
    assert "the bot holds no such position" in result.reasons


def test_a_short_entry_and_exit_round_trip(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    opened = env.pipeline.process(entry(action="enter_short", stop="103"), MARKS)
    assert opened.outcome == "ORDERED"
    assert env.ledger.account("a").positions[S].side == "SHORT"
    closed = run(env, entry(action="exit", stop=None, bar_close_ms=T + HOUR))
    assert closed.outcome == "ORDERED" and len(closed.closed_trades) == 1


# --------------------------------------------------------------------------------- bot runner
class ScriptedStrategy:
    """A test strategy, not one of the five bots: it follows a fixed script of intents."""

    name = "scripted"

    def __init__(self, script: list[Intent | None]) -> None:
        self.script = script
        self.seen_positions: list[OpenPosition | None] = []

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        self.seen_positions.append(position)
        return self.script.pop(0)


def bars(count: int) -> list[Candle]:
    return [
        Candle(T - (count - i) * HOUR, D(100), D(101), D(99), D(100), D(1)) for i in range(count)
    ]


def make_runner(env: Env, strategy: ScriptedStrategy) -> BotRunner:
    return BotRunner(
        bot_id="a",
        symbol=S,
        strategy=strategy,
        pipeline=env.pipeline,
        ledger=env.ledger,
        interval_ms=HOUR,
        clock_ms=lambda: NOW,
    )


def test_the_runner_turns_strategy_intents_into_orders_and_shows_the_position_back(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    strategy = ScriptedStrategy([Intent("enter_long", D(97)), None, Intent("exit")])
    runner = make_runner(env, strategy)
    first = runner.on_bar_close(bars(3), MARKS)
    assert first is not None and first.outcome == "ORDERED"
    assert runner.on_bar_close(bars(3), MARKS) is None
    # the third bar closes one hour later; its signal is dated T + HOUR
    env.now.ms = T + HOUR + 5_000
    history = bars(3)[:-1] + [Candle(T, D(100), D(101), D(99), D(100), D(1))]
    third = runner.on_bar_close(history, MARKS)
    assert third is not None and third.outcome == "ORDERED"
    assert strategy.seen_positions[0] is None
    assert strategy.seen_positions[1] is not None and strategy.seen_positions[1].side == "LONG"
    assert S not in env.ledger.account("a").positions


def test_a_runner_with_no_intent_writes_nothing(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    runner = make_runner(env, ScriptedStrategy([None]))
    assert runner.on_bar_close(bars(3), MARKS) is None
    assert audit(env) == []


def test_a_disabled_bot_that_wants_to_trade_is_stopped_at_the_validator(tmp_path: Path) -> None:
    env = make_env(tmp_path, enabled=())
    runner = make_runner(env, ScriptedStrategy([Intent("enter_long", D(97))]))
    result = runner.on_bar_close(bars(3), MARKS)
    assert result is not None and result.outcome == "REJECTED_VALIDATION"
    assert env.sim.orders == {}


def test_open_position_view_mirrors_the_ledger(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    assert open_position_view(env.ledger, "a", S) is None
    env.pipeline.process(entry(), MARKS)
    view = open_position_view(env.ledger, "a", S)
    assert view is not None
    ledger_position = env.ledger.account("a").positions[S]
    assert view.quantity == ledger_position.quantity
    assert view.stop_price == D(97)
    assert open_position_view(env.ledger, "unknown", S) is None


# ----------------------------------------------------------------- the repository's real config
def test_the_enabled_bots_of_the_repository_are_exactly_the_approved_five() -> None:
    # D-M9: the owner enabled all five for the one-week VST run (config/vst_run.yaml)
    config = load_config(ROOT / "config")
    assert enabled_bot_ids(config) == frozenset(config.bots)


def test_enabled_bot_ids_reads_the_yaml_flag(tmp_path: Path) -> None:
    config = load_config(ROOT / "config")
    flipped = config.model_copy(
        update={
            "bots": {
                k: v.model_copy(update={"enabled": k == "dip_buyer"})
                for k, v in config.bots.items()
            }
        }
    )
    assert enabled_bot_ids(flipped) == frozenset({"dip_buyer"})


def test_validator_rejects_a_non_positive_age_limit() -> None:
    with pytest.raises(ValueError, match="max_age_ms"):
        SignalValidator(enabled_bots=[], allowed_symbols=[], max_age_ms=0)
