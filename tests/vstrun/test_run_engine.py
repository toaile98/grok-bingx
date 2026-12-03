"""The run engine on the simulated exchange: bar flow, stop conditions, restart, auto-resume."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pytest

from hedge_fund.backtesting.models import InstrumentRules, Intent, OpenPosition
from hedge_fund.bots.rotator.strategy import RotatorEntry, RotatorPlan
from hedge_fund.config.loader import load_config
from hedge_fund.config.models import AppConfig
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.execution.simulator import SimulatedExchange
from hedge_fund.execution.store import OrderStore
from hedge_fund.monitoring.alerts import MemoryAlertSink
from hedge_fund.vstrun import RunEngine, RunSettings, build_engine
from hedge_fund.vstrun.engine import RESUME_KEY, STRATEGIES

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
S = "BTC-USDT"
HOUR = 3_600_000
DAY = 24 * HOUR
BASE = 1_700_000_000_000 // DAY * DAY + 5 * HOUR  # 05:00 UTC, so the next day is 19 h away
START = BASE + 10_000
RULES = InstrumentRules(S, 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))


class Clock:
    def __init__(self, ms: int = START) -> None:
        self.ms = ms

    def __call__(self) -> int:
        return self.ms


class FakeFeed:
    def __init__(self) -> None:
        self.prices = {S: D(100)}
        self.bars: dict[tuple[str, str], list[Candle]] = {}

    def price(self, symbol: str) -> Decimal:
        return self.prices[symbol]

    def closed_bars(self, symbol: str, interval: str, now_ms: int, limit: int) -> list[Candle]:
        return list(self.bars.get((symbol, interval), []))

    def funding(self, symbol: str, now_ms: int) -> list[tuple[int, Decimal]]:
        return []

    def add_bar(self, symbol: str, interval: str, open_ms: int) -> None:
        p = self.prices[symbol]
        self.bars.setdefault((symbol, interval), []).append(Candle(open_ms, p, p, p, p, D(1)))


class Scripted:
    """A strategy that returns what the test queued, one answer per bar."""

    name = "scripted"

    def __init__(self) -> None:
        self.intents: list[Intent | None] = []

    def on_bar(self, history: object, position: OpenPosition | None) -> Intent | None:
        return self.intents.pop(0) if self.intents else None


def make_settings(**overrides: object) -> RunSettings:
    values: dict[str, object] = {
        "approved_by_owner": True,
        "approval_reference": "test",
        "run_days": 7,
        "portfolio_loss_stop": D("0.05"),
        "symbols": (S,),
        "tick_seconds": 15,
        "max_signal_age_minutes": 30,
        "auto_resume_exchange_stop": True,
        "max_auto_resumes_per_24h": 3,
        "unprotected_grace_minutes": 5,
        "unknown_state_grace_minutes": 5,
    }
    values.update(overrides)
    return RunSettings(**values)  # type: ignore[arg-type]


def config_with(*enabled: str) -> AppConfig:
    config = load_config(ROOT / "config")
    # the scripted bot runs on 1h bars here so one helper can feed every test
    bots = {
        k: v.model_copy(
            update={
                "enabled": k in enabled,
                "timeframe": "1h" if k == "trend_rider" else v.timeframe,
            }
        )
        for k, v in config.bots.items()
    }
    return config.model_copy(update={"bots": bots})


@dataclass
class World:
    engine: RunEngine
    sim: SimulatedExchange
    store: OrderStore
    clock: Clock
    feed: FakeFeed
    script: Scripted
    one_way: list[bool] = field(default_factory=lambda: [True])
    sink: MemoryAlertSink = field(default_factory=MemoryAlertSink)

    def move(self, price: str, *, trigger_stops: bool = False) -> None:
        self.feed.prices[S] = D(price)
        self.sim.set_price(S, D(price), time_ms=self.clock.ms if trigger_stops else 0)

    def new_hour_bar(self) -> None:
        self.clock.ms = (self.clock.ms // HOUR + 1) * HOUR + 10_000
        self.feed.add_bar(S, "1h", self.clock.ms // HOUR * HOUR - HOUR)

    def entry(self, stop: str = "97") -> None:
        self.script.intents.append(Intent("enter_long", D(stop)))
        self.new_hour_bar()
        self.engine.tick()

    @property
    def net(self) -> Decimal:
        return self.sim.net_position(S)


def make_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: tuple[str, ...] = ("trend_rider",),
    settings: RunSettings | None = None,
    previous: World | None = None,
    rotator: object | None = None,
) -> World:
    config = config_with(*enabled)
    if previous is None:
        db = create_db_engine(f"sqlite:///{(tmp_path / 'run.db').as_posix()}")
        Base.metadata.create_all(db)
        store = OrderStore(create_session_factory(db))
        sim = SimulatedExchange()
        sim.set_price(S, D(100))
        clock, feed = Clock(), FakeFeed()
        feed.add_bar(S, "1h", BASE - HOUR)
        script = Scripted()
        one_way: list[bool] = [True]
    else:
        store, sim, clock, feed, script = (
            previous.store,
            previous.sim,
            previous.clock,
            previous.feed,
            previous.script,
        )
        one_way = previous.one_way
    monkeypatch.setitem(STRATEGIES, "trend_rider", lambda: script)  # type: ignore[arg-type]
    sink = MemoryAlertSink()
    engine = build_engine(
        config=config,
        settings=settings or make_settings(),
        store=store,
        gateway=sim,
        feed=feed,
        clock_ms=clock,
        initial_equity=config.system.portfolio.bot_equities(D(40_000)),
        rules={S: RULES},
        position_mode_is_one_way=lambda: one_way[0],
        exchange_rules=lambda: {S: RULES},
        alert_sinks=[sink],
        rotator=rotator,  # type: ignore[arg-type]
    )
    engine.begin()
    return World(engine, sim, store, clock, feed, script, one_way, sink)


# --------------------------------------------------------------------------------- bar flow
def test_a_new_bar_becomes_an_order_and_a_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    assert w.net == 0  # the history before the start is never traded
    w.entry()
    assert w.net > 0
    snap = w.engine.snapshot()
    assert snap["status"] == "RUNNING"
    assert [p["bot"] for p in snap["positions"]] == ["trend_rider"]
    assert w.sim.stops[S].stop_price == D(97)


def test_a_bar_is_never_processed_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.entry()
    w.script.intents.append(Intent("exit"))
    w.engine.tick()  # same bar, a later tick
    assert w.net > 0 and len(w.script.intents) == 1


def test_a_restart_neither_replays_a_bar_nor_forgets_the_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.entry()
    quantity = w.net
    w.script.intents.append(Intent("exit"))
    again = make_world(tmp_path, monkeypatch, previous=w)
    assert again.engine.begin() is False
    again.clock.ms += 20_000
    again.engine.tick()
    assert again.net == quantity and len(again.script.intents) == 1
    assert again.engine.snapshot()["positions"][0]["bot"] == "trend_rider"
    again.new_hour_bar()
    again.engine.tick()  # the next bar is processed normally: the exit now happens
    assert again.net == 0


def test_only_enabled_bots_trade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(tmp_path, monkeypatch, enabled=())
    w.engine.tick()
    w.script.intents.append(Intent("enter_long", D(97)))
    w.new_hour_bar()
    w.engine.tick()
    assert w.net == 0


# ---------------------------------------------------------------------------- stop conditions
def test_the_deadline_ends_the_run_flat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.entry()
    assert w.net > 0
    w.clock.ms += 7 * DAY
    report = w.engine.tick()
    assert report.status == "COMPLETED"
    assert w.net == 0
    assert w.engine.snapshot()["final_status"] == "COMPLETED"
    assert w.engine.tick().status == "COMPLETED"


def test_the_portfolio_loss_stop_halts_and_flattens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch, settings=make_settings(portfolio_loss_stop=D("0.0005")))
    w.engine.tick()
    w.entry()
    w.move("98")  # about 13 VUSDT unrealised loss on 20,000, more than 0.05 %
    w.clock.ms += 15_000
    report = w.engine.tick()
    assert report.status == "HALTED"
    assert "portfolio loss stop" in w.engine.snapshot()["halt_reason"]
    assert w.net == 0
    assert w.engine.snapshot()["kill_switch"] is True


def test_an_active_kill_switch_halts_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.entry()
    w.engine._manager.risk_state.activate_kill_switch("test", w.clock.ms)
    w.clock.ms += 15_000
    assert w.engine.tick().status == "HALTED"
    assert w.net == 0


def test_a_halted_run_stays_halted_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.clock.ms += 7 * DAY
    assert w.engine.tick().status == "COMPLETED"
    again = make_world(tmp_path, monkeypatch, previous=w)
    assert again.engine.begin() is False
    again.script.intents.append(Intent("enter_long", D(97)))
    again.new_hour_bar()
    assert again.engine.tick().status == "COMPLETED"
    assert again.net == 0


def test_a_position_without_a_verified_stop_halts_after_the_grace_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.entry()
    del w.sim.stops[S]
    w.sim.stop_place_failures = 99
    w.engine._manager.sync_exchange_stop(S)
    assert (S, "stop") in w.engine._manager.blocks
    w.clock.ms += 60_000
    assert w.engine.tick().status == "RUNNING"
    w.clock.ms += 6 * 60_000
    assert w.engine.tick().status == "HALTED"
    assert "no verified exchange stop" in w.engine.snapshot()["halt_reason"]


def test_an_exchange_state_that_stays_unknown_halts_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.one_way[0] = False  # startup keeps failing: not in One-way mode
    assert w.engine.tick().status == "RUNNING"
    w.clock.ms += 2 * 60_000
    assert w.engine.tick().status == "RUNNING"
    w.clock.ms += 4 * 60_000
    assert w.engine.tick().status == "HALTED"
    assert "unknown" in w.engine.snapshot()["halt_reason"]


def test_no_bar_is_traded_while_the_state_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.one_way[0] = False
    w.script.intents.append(Intent("enter_long", D(97)))
    w.new_hour_bar()
    w.engine.tick()
    assert w.net == 0


# ----------------------------------------------------------------------------- auto resume
def stop_out(w: World) -> None:
    w.move("96", trigger_stops=True)
    w.clock.ms += 120_000
    w.engine.tick()
    w.move("100")


def test_an_exchange_stop_pause_is_lifted_but_only_three_times_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    state = w.engine._manager.risk_state
    for _ in range(3):
        w.entry()
        assert w.net > 0
        stop_out(w)
        assert w.net == 0
        assert "trend_rider" not in state.paused
    w.entry()
    assert w.net > 0
    stop_out(w)
    assert "trend_rider" in state.paused  # the fourth in 24 hours stays paused
    assert len(w.store.get_state(RESUME_KEY)["trend_rider"]) == 3  # type: ignore[index]


def test_a_resume_keeps_the_high_water_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    state = w.engine._manager.risk_state
    w.entry()
    stop_out(w)
    # the high-water mark was not reset to the lower equity
    assert D(state.snapshot()["bot_hwm"]["trend_rider"]) == 4000


def test_drawdown_and_max_loss_pauses_are_never_lifted_by_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    state = w.engine._manager.risk_state
    state.paused["trend_rider"] = "bot drawdown: equity 3000 vs high-water 4000"
    w.clock.ms += 120_000
    w.engine.tick()
    assert "trend_rider" in state.paused


def test_auto_resume_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(tmp_path, monkeypatch, settings=make_settings(auto_resume_exchange_stop=False))
    w.engine.tick()
    w.entry()
    stop_out(w)
    assert "trend_rider" in w.engine._manager.risk_state.paused


# -------------------------------------------------------------------------------- rotator
class FakeRotator:
    def __init__(self, plan: RotatorPlan) -> None:
        self.plan = plan
        self.calls = 0

    def decide(
        self, daily: object, held: list[str], now_ms: int, last_exit_ms: object
    ) -> RotatorPlan:
        self.calls += 1
        return self.plan


def test_the_rotators_plan_goes_through_the_pipeline_once_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = RotatorPlan(rebalance_day=True, entries=[RotatorEntry(S, D(100), D(90))])
    rotator = FakeRotator(plan)
    w = make_world(tmp_path, monkeypatch, enabled=("rotator",), rotator=rotator)
    w.engine.tick()
    assert rotator.calls == 0  # the first daily bar after the start is not here yet
    w.clock.ms = (START // DAY + 1) * DAY + 10_000
    w.feed.add_bar(S, "1h", w.clock.ms // HOUR * HOUR - HOUR)
    w.engine.tick()
    assert rotator.calls == 1 and w.net > 0
    assert [p["bot"] for p in w.engine.snapshot()["positions"]] == ["rotator"]
    w.clock.ms += 20_000
    w.engine.tick()
    assert rotator.calls == 1  # once per daily bar


def test_a_rotator_with_the_two_allowed_symbols_never_opens_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make_world(tmp_path, monkeypatch, enabled=("rotator",))
    w.engine.tick()
    day = START // DAY + 1
    while day % 7:  # the next weekly rebalance day
        day += 1
    w.clock.ms = day * DAY + 10_000
    w.engine.tick()
    assert w.net == 0
    assert any("rotator" in line for line in w.engine.snapshot()["recent"])


# ---------------------------------------------------------------------------------- alerts
def test_alerts_go_to_the_given_sinks_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(tmp_path, monkeypatch)
    w.engine.tick()
    w.engine._manager.risk_state.activate_kill_switch("test", w.clock.ms)
    w.clock.ms += 15_000
    w.engine.tick()
    assert any(a.severity == "CRITICAL" for a in w.sink.alerts)
