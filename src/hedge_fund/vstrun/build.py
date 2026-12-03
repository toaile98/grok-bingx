"""Wires the run engine from an exchange gateway and read-only probes.

The same function builds the engine for the real VST gateway and for the simulator in the tests,
so what the tests exercise is what runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.config.models import AppConfig
from hedge_fund.execution.durability import attach_risk_persistence
from hedge_fund.execution.gateway import ExchangeGateway
from hedge_fund.execution.kill_switch import KillSwitchController
from hedge_fund.execution.order_manager import OrderManager, rebuild_ledger
from hedge_fund.execution.startup import Check, StartupSequence
from hedge_fund.execution.store import OrderStore
from hedge_fund.execution.supervisor import Supervisor
from hedge_fund.market_data.freshness import check_freshness
from hedge_fund.market_data.timeframes import interval_ms
from hedge_fund.monitoring.alerts import AlertDispatcher, AlertSink
from hedge_fund.monitoring.health import HealthMonitor
from hedge_fund.risk.engine import RiskEngine
from hedge_fund.risk.state import RiskState
from hedge_fund.signals import SignalPipeline, SignalValidator, enabled_bot_ids
from hedge_fund.vstrun.engine import RotatorLike, RunEngine
from hedge_fund.vstrun.feed import MarketFeed
from hedge_fund.vstrun.settings import RunSettings

SLIPPAGE_RATE = Decimal("0.0005")


def build_engine(
    *,
    config: AppConfig,
    settings: RunSettings,
    store: OrderStore,
    gateway: ExchangeGateway,
    feed: MarketFeed,
    clock_ms: Callable[[], int],
    initial_equity: Mapping[str, Decimal],
    rules: Mapping[str, InstrumentRules],
    position_mode_is_one_way: Callable[[], bool],
    exchange_rules: Callable[[], Mapping[str, InstrumentRules]],
    alert_sinks: Sequence[AlertSink],
    log: Callable[[str], None] = lambda _m: None,
    rotator: RotatorLike | None = None,
) -> RunEngine:
    params = config.risk.risk
    ledger = rebuild_ledger(store, initial_equity)
    state = RiskState(params)
    attach_risk_persistence(state, store, clock_ms)
    risk = RiskEngine(params, ledger, state, slippage_rate=SLIPPAGE_RATE)
    manager = OrderManager(
        ledger=ledger,
        risk_state=state,
        gateway=gateway,
        store=store,
        rules={s: rules[s] for s in settings.symbols},
        slippage_rate=SLIPPAGE_RATE,
        clock_ms=clock_ms,
    )
    alerts = AlertDispatcher(alert_sinks, clock_ms, repeat_after_s=600)
    marks: dict[str, Decimal] = {}

    def current_marks() -> Mapping[str, Decimal]:
        return marks

    def data_checks() -> list[Check]:
        checks: list[Check] = []
        now = clock_ms()
        for symbol in settings.symbols:
            bars = feed.closed_bars(symbol, "1h", now, 3)
            latest = bars[-1].open_time_ms if bars else None
            fresh = check_freshness(latest, "1h", now, max_lag_bars=3)
            checks.append(Check(f"{symbol} 1h bars", fresh.ok, fresh.reason))
        return checks

    kill = KillSwitchController(manager, alerts, clock_ms, current_marks)
    monitor = HealthMonitor(manager, alerts, clock_ms, current_marks, data_checks=data_checks)
    supervisor = Supervisor(manager, kill, monitor, alerts, clock_ms, current_marks)
    startup = StartupSequence(
        manager,
        position_mode_is_one_way=position_mode_is_one_way,
        exchange_rules=exchange_rules,
        data_checks=data_checks,
        alerts=alerts,
        clock_ms=clock_ms,
    )
    enabled = enabled_bot_ids(config)
    validator = SignalValidator(
        enabled_bots=enabled,
        allowed_symbols=settings.symbols,
        max_age_ms=settings.max_signal_age_minutes * 60_000,
    )
    pipeline = SignalPipeline(validator=validator, risk=risk, manager=manager, clock_ms=clock_ms)
    timeframes = {bot: config.bots[bot].timeframe for bot in enabled}
    # interval_ms validates every timeframe up front
    for timeframe in timeframes.values():
        interval_ms(timeframe)
    return RunEngine(
        settings=settings,
        marks=marks,
        bot_timeframes=timeframes,
        manager=manager,
        risk=risk,
        pipeline=pipeline,
        supervisor=supervisor,
        kill_switch=kill,
        startup=startup,
        feed=feed,
        clock_ms=clock_ms,
        initial_equity=initial_equity,
        log=log,
        rotator=rotator,
    )
