from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from sqlalchemy.exc import IntegrityError

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.config.models import RiskFile, RiskParams
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.execution.gateway import ExchangeOrder, OrderRequest, StopFill
from hedge_fund.execution.order_manager import (
    BotRequest,
    OrderManager,
    rebuild_ledger,
)
from hedge_fund.execution.simulator import SimulatedExchange
from hedge_fund.execution.states import (
    TERMINAL_STATES,
    InvalidTransitionError,
    OrderState,
    assert_transition,
)
from hedge_fund.execution.store import OrderStore
from hedge_fund.portfolio.ledger import PortfolioLedger
from hedge_fund.portfolio.netting import ExchangeStop
from hedge_fund.risk.engine import Decision, EntryProposal, ExitProposal, RiskEngine
from hedge_fund.risk.state import RiskState

D = Decimal
S = "BTC-USDT"
T = 1_700_000_000_000
BOTS = ["a", "b", "c"]
RULES = InstrumentRules(S, 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))
MARKS = {S: D(100)}


class Clock:
    def __init__(self) -> None:
        self.now = T

    def __call__(self) -> int:
        self.now += 10
        return self.now


@dataclass
class Env:
    manager: OrderManager
    ledger: PortfolioLedger
    state: RiskState
    risk: RiskEngine
    sim: SimulatedExchange
    store: OrderStore


def params() -> RiskParams:
    # Order Manager mechanics are tested with fixed numbers (1% risk, 10x), not with the production
    # config, which the owner tightens over time (see tests/safety/test_risk_config_ratchet.py).
    raw = yaml.safe_load(Path("config/risk.yaml").read_text(encoding="utf-8"))
    raw["risk"].update(
        risk_per_trade=0.01,
        risk_per_trade_config_max=0.05,
        hard_max_risk_per_trade=0.10,
        max_leverage=10,
    )
    return RiskFile.model_validate(raw).risk


def make_env(tmp_path: Path, known: bool = True) -> Env:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'orders.db').as_posix()}")
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    ledger = PortfolioLedger({b: D(2000) for b in BOTS})
    state = RiskState(params())
    state.set_exchange_state_known(known)
    state.update(T, ledger, {})
    risk = RiskEngine(params(), ledger, state, slippage_rate=D("0.0005"))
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
    return Env(manager, ledger, state, risk, sim, store)


def entry_req(
    env: Env, sid: str, qty: str, side: str = "LONG", stop: str | None = None
) -> BotRequest:
    stop_price = D(stop or ("97" if side == "LONG" else "103"))
    proposal = EntryProposal(sid, S, side, D(100), stop_price, T)  # type: ignore[arg-type]
    decision = env.risk.evaluate_entry(proposal, RULES, MARKS)
    assert decision.approved, decision.reasons
    signed = D(qty) if side == "LONG" else -D(qty)
    return BotRequest(sid, S, signed, "ENTRY", decision, stop_price)


def exit_req(env: Env, sid: str, qty: str | None = None) -> BotRequest:
    position = env.ledger.account(sid).positions[S]
    quantity = position.quantity if qty is None else D(qty)
    decision = env.risk.evaluate_exit(ExitProposal(sid, S, quantity))
    signed = -quantity if position.side == "LONG" else quantity
    return BotRequest(sid, S, signed, "EXIT", decision)


def states(env: Env, cid: str) -> list[str]:
    return [to for _, to, _ in env.store.events(cid)]


# ------------------------------------------------------------------------------ state machine
def test_terminal_states_have_no_exits_and_unknown_must_reconcile_first() -> None:
    for state in TERMINAL_STATES:
        for other in OrderState:
            with pytest.raises(InvalidTransitionError):
                assert_transition(state, other)
    with pytest.raises(InvalidTransitionError):
        assert_transition(OrderState.UNKNOWN, OrderState.FILLED)
    with pytest.raises(InvalidTransitionError):
        assert_transition(OrderState.CREATED, OrderState.SUBMITTED)
    assert_transition(OrderState.UNKNOWN, OrderState.RECONCILING)
    assert_transition(OrderState.RECONCILING, OrderState.FILLED)


def test_a_request_cannot_exist_without_risk_approval() -> None:
    rejected = Decision(False, D(0), D(0), D(0), D(0), D(0), ())
    with pytest.raises(ValueError, match="approval"):
        BotRequest("a", S, D(1), "EXIT", rejected)
    approved = Decision(True, D(1), D(0), D(0), D(0), D(1), ())
    with pytest.raises(ValueError, match="larger"):
        BotRequest("a", S, D(2), "EXIT", approved)
    with pytest.raises(ValueError, match="stop"):
        BotRequest("a", S, D(1), "ENTRY", approved)


def test_the_idempotency_key_is_unique_in_the_store(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.store.create_order(
        client_order_id="x1", symbol=S, side="BUY", quantity=D(1), reduce_only=False,
        requests=[], now_ms=T,
    )  # fmt: skip
    with pytest.raises(IntegrityError):
        env.store.create_order(
            client_order_id="x1", symbol=S, side="BUY", quantity=D(1), reduce_only=False,
            requests=[], now_ms=T,
        )  # fmt: skip


# ----------------------------------------------------------------------------- happy paths
def test_simple_entry_fills_books_the_bot_and_places_the_exchange_stop(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert result.state == OrderState.FILLED
    assert states(env, result.client_order_id) == [
        "CREATED", "VALIDATING", "APPROVED", "SUBMITTED", "FILLED",
    ]  # fmt: skip
    position = env.ledger.account("a").positions[S]
    assert position.quantity == D(5) and position.entry_price == D("100.05")
    assert position.fees_paid == D("0.250125")
    assert env.sim.net_position(S) == D(5)
    assert env.sim.stops[S] == ExchangeStop(S, "LONG", D(97))
    allocations = env.store.allocations(result.client_order_id)
    assert [(a.strategy_id, a.signed_quantity, a.internal) for a in allocations] == [
        ("a", D(5), False)
    ]
    assert env.store.get(result.client_order_id).filled_quantity == D(5)


def test_opposite_requests_are_netted_and_only_the_net_reaches_the_exchange(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    result = env.manager.submit_batch(
        S, [entry_req(env, "a", "3"), entry_req(env, "b", "1", side="SHORT")], MARKS
    )
    assert result.state == OrderState.FILLED
    assert env.sim.calls[0].startswith("submit:") and env.sim.orders[
        result.client_order_id
    ].request.quantity == D(2)
    assert env.ledger.account("a").positions[S].quantity == D(3)
    assert env.ledger.account("b").positions[S].signed_quantity == D(-1)
    assert env.ledger.net_quantity(S) == env.sim.net_position(S) == D(2)
    kinds = sorted(
        (a.strategy_id, a.internal) for a in env.store.allocations(result.client_order_id)
    )
    assert kinds == [("a", False), ("a", True), ("b", True)]
    internal_prices = {a.strategy_id: a.price for a in env.store.allocations() if a.internal}
    assert internal_prices == {"a": D("100.05"), "b": D("99.95")}


def test_a_batch_that_nets_to_zero_sends_nothing_and_the_exchange_stop_follows(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(
        S, [entry_req(env, "a", "3"), entry_req(env, "b", "1", side="SHORT")], MARKS
    )
    submits_before = [c for c in env.sim.calls if c.startswith("submit:")]
    result = env.manager.submit_batch(
        S, [exit_req(env, "a"), entry_req(env, "c", "3", stop="96")], MARKS
    )
    assert result.state == OrderState.FILLED
    assert [c for c in env.sim.calls if c.startswith("submit:")] == submits_before
    assert S not in env.ledger.account("a").positions
    assert env.ledger.account("c").positions[S].quantity == D(3)
    assert env.ledger.net_quantity(S) == env.sim.net_position(S) == D(2)
    assert len(result.closed_trades) == 1 and result.closed_trades[0].strategy_id == "a"
    assert env.sim.stops[S] == ExchangeStop(S, "LONG", D(96))  # widest stop of the long bots left
    assert any(c.startswith("replace_stop") for c in env.sim.calls)


def test_the_exchange_stop_is_resized_when_the_position_grows_or_shrinks_at_the_same_price(
    tmp_path: Path,
) -> None:
    # Found on VST: a closePosition stop keeps the quantity it was placed with.
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)
    assert env.sim.stops[S].quantity == D(3)
    env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS)  # same stop price (97)
    assert env.sim.stops[S] == ExchangeStop(S, "LONG", D(97))
    assert env.sim.stops[S].quantity == D(5)
    assert [c for c in env.sim.calls if c.startswith("replace_stop")] == [
        "replace_stop:BTC-USDT:97->97"
    ]
    env.manager.submit_batch(S, [exit_req(env, "a")], MARKS)  # the position shrinks, price same
    assert env.sim.stops[S].quantity == D(2)
    assert not env.manager.blocks


def test_a_full_exit_is_reduce_only_realizes_pnl_and_removes_the_exchange_stop(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.sim.set_price(S, D(110))
    result = env.manager.submit_batch(S, [exit_req(env, "a")], {S: D(110)})
    assert result.state == OrderState.FILLED
    order = env.sim.orders[result.client_order_id]
    assert order.request.reduce_only and order.request.side == "SELL"
    trade = result.closed_trades[0]
    assert trade.gross_pnl == (D("109.945") - D("100.05")) * 5
    assert env.sim.net_position(S) == 0 and S not in env.sim.stops


# ---------------------------------------------------------------------- refusals and gating
def test_exchange_rejection_leaves_the_books_untouched(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["reject"]
    result = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert result.state == OrderState.REJECTED
    assert not env.ledger.account("a").positions
    assert env.sim.net_position(S) == 0
    assert states(env, result.client_order_id)[-1] == "REJECTED"


def test_entries_are_refused_when_state_is_unknown_kill_switch_or_paused(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    request = entry_req(env, "a", "5")
    env.state.set_exchange_state_known(False)
    assert "exchange state is unknown" in env.manager.submit_batch(S, [request], MARKS).reasons
    env.state.set_exchange_state_known(True)
    env.state.kill_switch_active = True
    assert "kill switch is active" in env.manager.submit_batch(S, [request], MARKS).reasons
    env.state.kill_switch_active = False
    env.state.paused["a"] = "test"
    assert "a is paused" in env.manager.submit_batch(S, [request], MARKS).reasons
    assert env.sim.calls == []


def test_exits_still_go_through_when_entries_are_blocked(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.state.set_exchange_state_known(False)
    env.state.kill_switch_active = True
    result = env.manager.submit_batch(S, [exit_req(env, "a")], MARKS)
    assert result.state == OrderState.FILLED


def test_a_stale_exit_is_refused_by_the_manager_itself(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    stale = exit_req(env, "a")
    env.manager.submit_batch(S, [exit_req(env, "a")], MARKS)
    result = env.manager.submit_batch(S, [stale], MARKS)
    assert result.state == OrderState.REJECTED
    assert any("no position" in r for r in result.reasons)


def test_a_net_order_below_the_exchange_minimum_is_refused_whole(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    request = entry_req(env, "a", "0.00005")
    result = env.manager.submit_batch(S, [request], MARKS)
    assert result.state == OrderState.REJECTED
    assert not env.ledger.account("a").positions


def test_structural_misuse_raises(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    request = entry_req(env, "a", "5")
    with pytest.raises(ValueError):
        env.manager.submit_batch(S, [], MARKS)
    with pytest.raises(ValueError):
        env.manager.submit_batch(S, [request, request], MARKS)
    with pytest.raises(ValueError):
        env.manager.submit_batch("ETH-USDT", [request], MARKS)


# --------------------------------------------------------------------------- unknown outcomes
def test_a_lost_order_is_never_retried_and_is_settled_by_querying(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["lost"]
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert first.state == OrderState.UNKNOWN
    assert not env.ledger.account("a").positions
    blocked = env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS)
    assert any("unresolved order" in r for r in blocked.reasons)
    for attempt in (1, 2):
        report = env.manager.reconcile()
        assert not report.ok and env.store.get(first.client_order_id).state == OrderState.UNKNOWN
        assert env.store.get(first.client_order_id).recon_attempts == attempt
        assert not env.state.exchange_state_known
    report = env.manager.reconcile()
    assert report.ok and report.resolved_orders == [first.client_order_id]
    assert env.store.get(first.client_order_id).state == OrderState.REJECTED
    assert env.state.exchange_state_known
    assert sum(c.startswith("submit:") for c in env.sim.calls) == 1  # never retried


def test_an_executed_order_with_a_lost_reply_is_applied_exactly_once(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["executed_but_lost"]
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert first.state == OrderState.UNKNOWN
    assert env.sim.net_position(S) == D(5) and not env.ledger.account("a").positions
    report = env.manager.reconcile()
    assert report.ok
    assert env.store.get(first.client_order_id).state == OrderState.FILLED
    assert env.ledger.account("a").positions[S].quantity == D(5)
    assert env.sim.stops[S].stop_price == D(97)  # protection restored after reconciliation
    again = env.manager.reconcile()
    assert again.ok and env.ledger.account("a").positions[S].quantity == D(5)
    assert sum(c.startswith("submit:") for c in env.sim.calls) == 1  # no blind retry
    assert [s for _, s, _ in env.store.events(first.client_order_id)] == [
        "CREATED", "VALIDATING", "APPROVED", "SUBMITTED", "UNKNOWN", "RECONCILING", "FILLED",
    ]  # fmt: skip


def test_a_query_timeout_keeps_the_order_unknown(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["executed_but_lost"]
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.sim.query_timeouts = 1
    assert not env.manager.reconcile().ok
    assert env.store.get(first.client_order_id).state == OrderState.UNKNOWN
    assert env.manager.reconcile().ok


# ------------------------------------------------------------------------------ partial fills
def test_partial_fills_are_allocated_by_increments_and_never_taken_back(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["partial:0.5"]
    result = env.manager.submit_batch(
        S, [entry_req(env, "a", "3"), entry_req(env, "b", "2")], MARKS
    )
    assert result.state == OrderState.PARTIALLY_FILLED
    assert env.ledger.account("a").positions[S].quantity == D("1.5")
    assert env.ledger.account("b").positions[S].quantity == D(1)
    env.sim.fill_rest(result.client_order_id)
    report = env.manager.reconcile()
    assert report.ok
    assert env.store.get(result.client_order_id).state == OrderState.FILLED
    assert env.ledger.account("a").positions[S].quantity == D(3)
    assert env.ledger.account("b").positions[S].quantity == D(2)
    fees = sum((a.fees_paid for a in env.ledger.accounts.values()), D(0))
    assert fees == env.sim.orders[result.client_order_id].fee
    # the budget of bot a is the sum of the shares booked with each partial fill
    budget = env.ledger.account("a").positions[S].risk_budget
    assert float(budget) == pytest.approx(20 * 3 / 6.3492)


def test_cancel_after_a_partial_fill_keeps_exactly_what_was_filled(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["partial:0.4"]
    result = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert result.state == OrderState.PARTIALLY_FILLED
    env.manager.cancel_order(result.client_order_id)
    assert env.store.get(result.client_order_id).state == OrderState.CANCELED
    assert env.ledger.account("a").positions[S].quantity == D(2)
    assert env.sim.net_position(S) == D(2)
    with pytest.raises(ValueError):
        env.manager.cancel_order(result.client_order_id)


# ------------------------------------------------------------------------ exchange stop and drift
def test_a_stop_that_fired_while_the_app_was_away_flattens_every_bot_and_pauses_them(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.sim.set_price(S, D(95), time_ms=T + 5000)
    assert env.sim.net_position(S) == 0
    report = env.manager.reconcile()
    assert report.ok and len(report.closed_trades) == 1
    assert not env.ledger.account("a").positions
    assert "a" in env.state.paused
    assert any(e.kind == "exchange_stop_triggered" for e in env.state.events)
    stop_rows = [a for a in env.store.allocations() if a.reason == "exchange_stop"]
    assert len(stop_rows) == 1 and stop_rows[0].price == D(95)


def test_a_stop_fill_reported_one_read_late_blocks_once_then_books_on_the_next_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seen on VST (2026-12-03): the position went flat a moment before the stop order showed FILLED.
    # The first read after the flat position is empty; the next scheduled reconcile reads again.
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.sim.set_price(S, D(95), time_ms=T + 5000)
    real_pop = env.sim.pop_stop_fill
    empty_once = [True]

    def late_read(symbol: str) -> StopFill | None:
        if empty_once[0]:
            empty_once[0] = False
            return None
        return real_pop(symbol)

    monkeypatch.setattr(env.sim, "pop_stop_fill", late_read)
    first = env.manager.reconcile()
    assert not first.ok and S in first.differences
    assert not env.state.exchange_state_known  # entries stay refused until a clean reconcile
    assert env.ledger.account("a").positions  # not booked yet
    second = env.manager.reconcile()
    assert second.ok and len(second.closed_trades) == 1
    assert not env.ledger.account("a").positions
    assert env.state.exchange_state_known


def test_a_position_the_books_cannot_explain_blocks_entries_until_it_clears(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.positions[S] = D(1)
    report = env.manager.reconcile()
    assert not report.ok and S in report.differences
    assert not env.state.exchange_state_known
    env.state.set_exchange_state_known(True)  # even if something else says known
    assert any(
        "blocked" in r
        for r in env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS).reasons
    )
    env.sim.positions[S] = D(0)
    assert env.manager.reconcile().ok
    assert env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS).state == OrderState.FILLED


def test_a_failed_stop_placement_blocks_the_symbol_until_the_stop_is_in_place(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.sim.stop_place_failures = 1
    result = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert result.state == OrderState.FILLED
    assert (S, "stop") in env.manager.blocks and S not in env.sim.stops
    refused = env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS)
    assert refused.state == OrderState.REJECTED
    assert env.manager.reconcile().ok
    assert S in env.sim.stops and (S, "stop") not in env.manager.blocks
    assert env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS).state == OrderState.FILLED


def test_an_exchange_report_that_goes_backwards_is_an_anomaly_needing_an_operator(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["partial:0.5"]
    result = env.manager.submit_batch(S, [entry_req(env, "a", "4")], MARKS)
    env.sim.orders[result.client_order_id].filled = D(1)  # exchange now says less than before
    env.manager.reconcile()
    assert (S, "anomaly") in env.manager.blocks
    assert env.ledger.account("a").positions[S].quantity == D(2)  # nothing was taken back
    with pytest.raises(ValueError):
        env.manager.clear_anomaly(S, operator=" ", reason="x")
    env.manager.clear_anomaly(S, operator="owner", reason="checked the account")
    assert (S, "anomaly") not in env.manager.blocks


def test_an_exit_clipped_by_the_exchange_is_an_anomaly_not_a_booked_close(tmp_path: Path) -> None:
    # VST (observed) clips a reduce-only order that is larger than the position and still calls
    # it FILLED. The books say 5, the exchange held 3: the manager must not book half a story.
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    env.sim.positions[S] = D(3)

    def clipped(request: OrderRequest) -> ExchangeOrder:
        env.sim.positions[S] = D(0)
        return ExchangeOrder(request.client_order_id, "X9", "FILLED", D(3), D(100), D("0.15"))

    env.sim.submit_market_order = clipped  # type: ignore[method-assign]
    env.manager.submit_batch(S, [exit_req(env, "a")], MARKS)
    assert (S, "anomaly") in env.manager.blocks
    assert env.ledger.account("a").positions[S].quantity == D(5)  # nothing was booked
    assert not env.manager.reconcile().ok


# --------------------------------------------------------------------------------- recovery
def test_recovery_settles_orders_that_never_left_the_process(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    for cid in ("r1", "r2", "r3"):
        env.store.create_order(
            client_order_id=cid, symbol=S, side="BUY", quantity=D(1), reduce_only=False,
            requests=[], now_ms=T,
        )  # fmt: skip
    env.store.transition("r2", OrderState.VALIDATING, T)
    env.store.transition("r2", OrderState.APPROVED, T)
    env.store.transition("r3", OrderState.VALIDATING, T)
    env.store.transition("r3", OrderState.APPROVED, T)
    env.store.transition("r3", OrderState.SUBMITTED, T)
    env.manager.recover()
    assert env.store.get("r1").state == OrderState.REJECTED
    assert env.store.get("r2").state == OrderState.CANCELED
    assert env.store.get("r3").state == OrderState.UNKNOWN
    assert not env.state.exchange_state_known


def test_the_ledger_can_be_rebuilt_from_persisted_allocations(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(
        S, [entry_req(env, "a", "3"), entry_req(env, "b", "1", side="SHORT")], MARKS
    )
    env.manager.submit_batch(S, [exit_req(env, "a"), entry_req(env, "c", "3", stop="96")], MARKS)
    env.sim.set_price(S, D(104))
    env.manager.submit_batch(S, [exit_req(env, "b")], {S: D(104)})
    rebuilt = rebuild_ledger(env.store, {b: D(2000) for b in BOTS})

    def snapshot(ledger: PortfolioLedger) -> dict[str, object]:
        return {
            sid: (
                a.realized_pnl,
                a.fees_paid,
                {
                    s: (p.quantity, p.entry_price, p.stop_price, p.risk_budget, p.fees_paid)
                    for s, p in a.positions.items()
                },
            )
            for sid, a in ledger.accounts.items()
        }

    assert snapshot(rebuilt) == snapshot(env.ledger)
    assert rebuilt.equity(MARKS) == env.ledger.equity(MARKS)


def test_the_gateway_protocol_has_no_dangerous_capability() -> None:
    from hedge_fund.execution.gateway import ExchangeGateway

    methods = {name for name in dir(ExchangeGateway) if not name.startswith("_")}
    forbidden = ("withdraw", "transfer", "leverage", "margin", "position_mode", "limit")
    assert not [m for m in methods if any(word in m for word in forbidden)], methods
    assert "submit_market_order" in methods
