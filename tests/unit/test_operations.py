"""Sprint 10: safe startup, kill switch workflow, health monitor and supervisor (simulator)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.execution.durability import attach_risk_persistence
from hedge_fund.execution.kill_switch import (
    KillSwitchController,
    KillSwitchPolicy,
    ResumeRefusedError,
)
from hedge_fund.execution.order_manager import OrderManager, rebuild_ledger
from hedge_fund.execution.simulator import SimulatedExchange
from hedge_fund.execution.startup import Check, StartupSequence, StartupState
from hedge_fund.execution.states import OrderState
from hedge_fund.execution.store import OrderStore
from hedge_fund.execution.supervisor import Supervisor
from hedge_fund.monitoring.alerts import AlertDispatcher, MemoryAlertSink
from hedge_fund.monitoring.health import HealthMonitor
from hedge_fund.portfolio.ledger import PortfolioLedger
from hedge_fund.portfolio.netting import ExchangeStop
from hedge_fund.risk.engine import EntryProposal, RiskEngine
from hedge_fund.risk.state import RiskState
from tests.unit.test_order_manager import (
    BOTS,
    MARKS,
    RULES,
    Clock,
    S,
    T,
    exit_req,
    params,
)

D = Decimal
INITIAL = {b: D(2000) for b in BOTS}


@dataclass
class World:
    """One 'process' on top of an exchange and a database that outlive it."""

    sim: SimulatedExchange
    store: OrderStore
    db: Path
    clock: Clock
    ledger: PortfolioLedger
    state: RiskState
    risk: RiskEngine
    manager: OrderManager
    sink: MemoryAlertSink
    alerts: AlertDispatcher
    marks: dict[str, Decimal]

    def kill_switch(self) -> KillSwitchController:
        return KillSwitchController(self.manager, self.alerts, self.clock, lambda: self.marks)

    def startup(
        self,
        *,
        one_way: bool = True,
        rules: InstrumentRules | None = None,
        data: list[Check] | None = None,
    ) -> StartupSequence:
        return StartupSequence(
            self.manager,
            position_mode_is_one_way=lambda: one_way,
            exchange_rules=lambda: {S: rules or RULES},
            data_checks=lambda: data or [],
            alerts=self.alerts,
            clock_ms=self.clock,
        )

    def monitor(self, **options: object) -> HealthMonitor:
        return HealthMonitor(
            self.manager,
            self.alerts,
            self.clock,
            lambda: self.marks,
            **options,  # type: ignore[arg-type]
        )

    def supervisor(self, **options: object) -> Supervisor:
        return Supervisor(
            self.manager,
            self.kill_switch(),
            self.monitor(),
            self.alerts,
            self.clock,
            lambda: self.marks,
            **options,  # type: ignore[arg-type]
        )


def entry_req_for(world: World, bot: str, qty: str):  # type: ignore[no-untyped-def]
    from hedge_fund.execution.order_manager import BotRequest

    proposal = EntryProposal(bot, S, "LONG", D(100), D(97), T)
    decision = world.risk.evaluate_entry(proposal, RULES, MARKS)
    assert decision.approved, decision.reasons
    return BotRequest(bot, S, D(qty), "ENTRY", decision, D(97))


def boot(
    tmp_path: Path,
    *,
    sim: SimulatedExchange | None = None,
    clock: Clock | None = None,
    rebuild: bool = False,
) -> World:
    """Start a 'process'. With ``rebuild`` the books come from the database, as after a restart."""
    db = tmp_path / "ops.db"
    engine = create_db_engine(f"sqlite:///{db.as_posix()}")
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    clock = clock or Clock()
    if sim is None:
        sim = SimulatedExchange()
        sim.set_price(S, D(100))
    ledger = rebuild_ledger(store, INITIAL) if rebuild else PortfolioLedger(INITIAL)
    state = RiskState(params())
    attach_risk_persistence(state, store, clock)
    risk = RiskEngine(params(), ledger, state, slippage_rate=D("0.0005"))
    manager = OrderManager(
        ledger=ledger,
        risk_state=state,
        gateway=sim,
        store=store,
        rules={S: RULES},
        slippage_rate=D("0.0005"),
        clock_ms=clock,
    )
    sink = MemoryAlertSink()
    return World(
        sim,
        store,
        db,
        clock,
        ledger,
        state,
        risk,
        manager,
        sink,
        AlertDispatcher([sink], clock, repeat_after_s=600),
        dict(MARKS),
    )


def titles(world: World) -> list[str]:
    return [a.title for a in world.sink.alerts]


def severities(world: World) -> list[str]:
    return [a.severity for a in world.sink.alerts]


def open_long(world: World, bot: str = "a", qty: str = "3") -> None:
    world.state.set_exchange_state_known(True)
    result = world.manager.submit_batch(S, [entry_req_for(world, bot, qty)], MARKS)
    assert result.state == OrderState.FILLED


# ===================================================================================== startup
def test_a_clean_start_becomes_ready_and_allows_entries(tmp_path: Path) -> None:
    world = boot(tmp_path)
    assert world.state.exchange_state_known is False  # SAFE_STARTUP until the checks pass
    report = world.startup().run()
    assert report.state == StartupState.READY and report.entries_possible
    assert world.state.exchange_state_known is True
    assert world.store.get_state("startup")["state"] == "READY"  # type: ignore[index]
    assert world.sink.alerts == []


def test_entries_are_refused_until_startup_has_passed(tmp_path: Path) -> None:
    world = boot(tmp_path)
    proposal = EntryProposal("a", S, "LONG", D(100), D(97), T)
    assert not world.risk.evaluate_entry(proposal, RULES, MARKS).approved
    world.startup().run()
    assert world.risk.evaluate_entry(proposal, RULES, MARKS).approved


@pytest.mark.parametrize(
    ("options", "failed"),
    [
        ({"one_way": False}, "position_mode_one_way"),
        ({"rules": InstrumentRules(S, 4, D("0.001"), D(2), D("0.0002"), D("0.0005"))},
         "contract_rules_match"),
        ({"data": [Check("BTC-USDT 1h", False, "stale")]}, "market_data_fresh"),
    ],
)  # fmt: skip
def test_a_failed_check_blocks_entries_even_though_the_books_reconcile(
    tmp_path: Path, options: dict[str, object], failed: str
) -> None:
    world = boot(tmp_path)
    report = world.startup(**options).run()  # type: ignore[arg-type]
    assert report.state == StartupState.BLOCKED
    assert [c.name for c in report.failed] == [failed]
    assert world.state.exchange_state_known is False
    assert severities(world) == ["CRITICAL"] and "Startup blocked" in titles(world)[0]


def test_a_probe_that_cannot_answer_is_a_failed_check(tmp_path: Path) -> None:
    world = boot(tmp_path)

    def broken() -> bool:
        raise OSError("network down")

    sequence = StartupSequence(
        world.manager,
        position_mode_is_one_way=broken,
        exchange_rules=lambda: {S: RULES},
        clock_ms=world.clock,
    )
    report = sequence.run()
    assert report.state == StartupState.BLOCKED
    assert "could not be checked: OSError" in report.failed[0].detail


def test_a_start_with_an_unexplained_exchange_position_is_blocked(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.sim.positions[S] = D(2)  # someone opened a position while we were down
    report = world.startup().run()
    assert report.state == StartupState.BLOCKED
    assert "books_match_exchange" in [c.name for c in report.failed]
    assert world.state.exchange_state_known is False


def test_a_symbol_with_no_protective_stop_blocks_the_start(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    again = boot(tmp_path, sim=world.sim, rebuild=True)
    again.sim.stop_place_failures = 1
    del again.sim.stops[S]  # the stop vanished while we were down
    report = again.startup().run()
    assert report.state == StartupState.BLOCKED
    assert "no_symbol_blocked" in [c.name for c in report.failed]


def test_a_kill_switch_restored_from_disk_survives_the_start_and_is_reported(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    world.state.activate_kill_switch("drawdown", T)
    again = boot(tmp_path, sim=world.sim)
    report = again.startup().run()
    assert report.state == StartupState.READY and not report.entries_possible
    assert any("kill switch is on" in n for n in report.notes)
    assert again.state.kill_switch_active  # not cleared by a restart
    assert "Started with restrictions" in titles(again)


def test_a_restart_rebuilds_the_books_and_finds_a_stop_that_fired_while_down(
    tmp_path: Path,
) -> None:
    first = boot(tmp_path)
    open_long(first, "a", "3")
    assert first.sim.stops[S].stop_price == D(97)

    first.sim.set_price(S, D(90), time_ms=T + 5)  # the exchange stop fires; the app is not running

    second = boot(tmp_path, sim=first.sim, clock=first.clock, rebuild=True)
    assert second.ledger.account("a").positions[S].quantity == D(3)  # rebuilt from the database
    report = second.startup().run()
    assert report.state == StartupState.READY
    assert S not in second.ledger.account("a").positions  # booked as an exchange-stop close
    assert "exchange stop triggered" in second.state.paused["a"]
    third = boot(tmp_path, sim=first.sim, clock=first.clock, rebuild=True)
    assert "exchange stop triggered" in third.state.paused["a"]  # the pause itself survived
    assert S not in third.ledger.account("a").positions


# ================================================================================ kill switch
def test_the_workflow_blocks_entries_keeps_the_position_and_its_stop_and_alerts(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world)
    controller = world.kill_switch()
    report = controller.trigger("operator pressed the button")
    assert report.clean and report.entries_blocked and report.reconciled
    assert world.sim.net_position(S) == D(3)  # HOLD_AND_PROTECT: nothing is closed
    assert world.sim.stops[S].stop_price == D(97)
    proposal = EntryProposal("b", S, "LONG", D(100), D(97), T)
    assert not world.risk.evaluate_entry(proposal, RULES, MARKS).approved
    assert severities(world) == ["CRITICAL"] and "KILL SWITCH" in titles(world)[0]
    assert controller.policy is KillSwitchPolicy.HOLD_AND_PROTECT


def test_exits_stay_allowed_while_the_kill_switch_is_on(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    world.kill_switch().trigger("test")
    result = world.manager.submit_batch(S, [exit_req(world, "a")], MARKS)  # type: ignore[arg-type]
    assert result.state == OrderState.FILLED and world.sim.net_position(S) == 0


def test_the_workflow_puts_back_a_stop_that_is_missing(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    del world.sim.stops[S]
    report = world.kill_switch().trigger("test")
    assert report.stops_ok == {S: True} and world.sim.stops[S].stop_price == D(97)


def test_a_stop_that_cannot_be_restored_makes_the_report_unclean_and_says_so(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world)
    del world.sim.stops[S]
    world.sim.stop_place_failures = 5
    report = world.kill_switch().trigger("test")
    assert report.stops_ok == {S: False} and not report.clean
    assert "MISSING" in world.sink.alerts[0].detail


def test_working_orders_are_cancelled_by_the_workflow(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.state.set_exchange_state_known(True)
    world.sim.submit_script = ["partial:0.5"]
    result = world.manager.submit_batch(S, [entry_req_for(world, "a", "4")], MARKS)
    assert result.state == OrderState.PARTIALLY_FILLED
    report = world.kill_switch().trigger("test")
    assert report.cancelled_orders == [result.client_order_id]
    assert world.store.get(result.client_order_id).state == OrderState.CANCELED
    assert world.sim.net_position(S) == D(2) == world.ledger.net_quantity(S)


def test_the_workflow_runs_once_per_activation_and_again_after_a_restart(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world)
    controller = world.kill_switch()
    assert controller.check() is None  # not active
    world.state.activate_kill_switch("drawdown", T)
    assert controller.check() is not None
    assert controller.check() is None  # already handled
    assert len(world.sink.alerts) == 1

    again = boot(tmp_path, sim=world.sim, rebuild=True)
    assert again.state.kill_switch_active
    assert again.kill_switch().check() is not None  # a new process verifies it all again


def test_resume_needs_an_active_switch_a_name_a_reason_and_clean_books(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    controller = world.kill_switch()
    with pytest.raises(ResumeRefusedError, match="not active"):
        controller.resume(operator="op", reason="r")
    controller.trigger("test")
    with pytest.raises(ResumeRefusedError, match="operator name"):
        controller.resume(operator=" ", reason="r")
    world.sim.positions[S] = D(5)  # the exchange disagrees with the books
    with pytest.raises(ResumeRefusedError, match="reconciliation differs"):
        controller.resume(operator="op", reason="looked")
    assert world.state.kill_switch_active and world.state.exchange_state_known is False


def test_a_clean_resume_lifts_the_switch_resets_the_high_water_mark_and_alerts(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world)
    controller = world.kill_switch()
    controller.trigger("test")
    controller.resume(operator="toai", reason="checked the account in the BingX UI")
    assert not world.state.kill_switch_active and world.state.exchange_state_known
    assert world.store.get_state("risk_state")["kill_switch_active"] is False  # type: ignore[index]
    assert titles(world)[-1] == "Kill switch lifted"
    proposal = EntryProposal("b", S, "LONG", D(100), D(97), T)
    assert world.risk.evaluate_entry(proposal, RULES, MARKS).approved
    # a second trigger alerts again (the key was re-armed)
    controller.trigger("again")
    assert titles(world).count("KILL SWITCH: again") == 1


def test_resume_is_refused_while_a_symbol_is_blocked(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    controller = world.kill_switch()
    controller.trigger("test")
    world.manager.blocks[(S, "anomaly")] = "something odd"
    with pytest.raises(ResumeRefusedError, match="blocked"):
        controller.resume(operator="op", reason="r")


# ============================================================================== health monitor
def test_the_snapshot_reports_equity_exposure_and_costs_and_stores_it_once_a_minute(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world, "a", "3")
    monitor = world.monitor(db_path=world.db, snapshot_every_s=60)
    snap = monitor.check()
    assert snap.portfolio_equity is not None and snap.portfolio_equity < D(6000)  # fees
    assert snap.gross_exposure is not None and snap.gross_exposure == snap.net_exposure
    assert snap.gross_exposure > 0 and snap.fees_total > 0 and (snap.db_bytes or 0) > 0
    assert set(snap.bot_equity) == set(BOTS) and snap.healthy
    monitor.check()
    assert len(world.store.equity_snapshots(None)) == 1
    world.clock.now += 61_000
    monitor.check()
    assert len(world.store.equity_snapshots(None)) == 2
    assert len(world.store.equity_snapshots("a")) == 2


def test_an_anomaly_alerts_critical_once_and_rearms_when_it_is_cleared(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.state.set_exchange_state_known(True)
    monitor = world.monitor()
    world.manager.blocks[(S, "anomaly")] = "odd fill"
    snap = monitor.check()
    monitor.check()
    assert not snap.healthy and snap.blocks
    assert [a.severity for a in world.sink.alerts if "blocked" in a.title] == ["CRITICAL"]
    world.manager.clear_anomaly(S, operator="op", reason="inspected")
    world.state.set_exchange_state_known(True)
    assert monitor.check().healthy
    world.manager.blocks[(S, "anomaly")] = "odd fill again"
    monitor.check()
    assert len([a for a in world.sink.alerts if "blocked" in a.title]) == 2


def test_an_order_stuck_in_flight_raises_a_warning_after_the_threshold(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.state.set_exchange_state_known(True)
    world.sim.submit_script = ["lost"]
    world.manager.submit_batch(S, [entry_req_for(world, "a", "3")], MARKS)
    assert world.store.active_orders()
    monitor = world.monitor(unresolved_after_s=120)
    assert "unresolved orders" not in monitor.check().problems
    world.clock.now += 130_000
    snap = monitor.check()
    assert "unresolved orders" in snap.problems and snap.oldest_unresolved_s > 120
    assert "Orders unresolved for too long" in titles(world)


def test_data_problems_and_a_failing_data_probe_are_reported_not_raised(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.state.set_exchange_state_known(True)
    snap = world.monitor(data_checks=lambda: [Check("BTC-USDT 1h", False, "stale")]).check()
    assert snap.data_problems == ["BTC-USDT 1h: stale"]

    def broken() -> list[Check]:
        raise RuntimeError("db locked")

    snap = world.monitor(data_checks=broken).check()
    assert snap.data_problems == ["data check failed: RuntimeError"]


def test_missing_marks_are_a_problem_not_a_crash(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    world.marks.clear()
    snap = world.monitor().check()
    assert snap.portfolio_equity is None and "cannot value the books" in snap.problems


def test_paused_bots_alert_and_the_alert_clears_when_they_resume(tmp_path: Path) -> None:
    world = boot(tmp_path)
    world.state.set_exchange_state_known(True)
    monitor = world.monitor()
    world.state.paused["a"] = "max loss"
    monitor.check()
    assert "a is paused" in titles(world)
    world.state.resume_bot("a", operator="op", reason="r", current_equity=D(2000), now_ms=T)
    monitor.check()
    world.state.paused["a"] = "max loss again"
    monitor.check()
    assert titles(world).count("a is paused") == 2


# ================================================================================== supervisor
def test_a_drawdown_found_by_the_tick_turns_the_kill_switch_on_and_runs_the_workflow(
    tmp_path: Path,
) -> None:
    world = boot(tmp_path)
    open_long(world)
    supervisor = world.supervisor()
    first = supervisor.tick()
    assert first.kill_switch is None and not world.state.kill_switch_active
    world.ledger.accounts["b"].realized_pnl -= D(1500)  # a loss of 25% of the portfolio
    result = supervisor.tick()
    assert world.state.kill_switch_active
    assert result.kill_switch is not None and result.kill_switch.clean
    assert any("kill_switch" in e for e in result.risk_events)
    assert result.health.kill_switch and "kill switch active" in result.health.problems
    assert "KILL SWITCH" in titles(world)[-1] or any("KILL SWITCH" in t for t in titles(world))
    # the next tick does not repeat the workflow
    assert supervisor.tick().kill_switch is None


def test_the_tick_reconciles_on_a_schedule_and_alerts_when_a_stop_fired(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    supervisor = world.supervisor(reconcile_every_s=60)
    assert supervisor.tick().reconciliation is not None
    assert supervisor.tick().reconciliation is None  # not due yet
    world.sim.set_price(S, D(90), time_ms=T + 1)  # the exchange stop fires
    world.clock.now += 61_000
    result = supervisor.tick()
    assert result.reconciliation is not None and result.reconciliation.closed_trades
    assert any("Exchange stop fired" in t for t in titles(world))
    assert "exchange stop triggered" in world.state.paused["a"]


def test_a_tick_without_mark_prices_still_runs_and_reports(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    world.marks.clear()
    result = world.supervisor().tick()
    assert result.health.portfolio_equity is None
    assert "cannot value the books" in result.health.problems


def test_the_stop_the_simulator_holds_is_the_one_the_manager_asked_for(tmp_path: Path) -> None:
    world = boot(tmp_path)
    open_long(world)
    assert world.sim.stops[S] == ExchangeStop(S, "LONG", D(97))
