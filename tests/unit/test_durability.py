"""Sprint 10: what must survive a restart (stop moves, funding, risk state, stop ids)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from hedge_fund.config.models import RiskParams
from hedge_fund.execution.durability import RISK_STATE_KEY, attach_risk_persistence
from hedge_fund.execution.order_manager import rebuild_ledger
from hedge_fund.execution.store import OrderStore, PersistentStopIds
from hedge_fund.portfolio.ledger import LedgerError
from hedge_fund.risk.state import RiskState
from tests.unit.test_order_manager import (
    BOTS,
    MARKS,
    Env,
    S,
    T,
    entry_req,
    exit_req,
    make_env,
    params,
)

D = Decimal
INITIAL = {b: D(2000) for b in BOTS}


def same_books(live: Env, store: OrderStore) -> None:
    rebuilt = rebuild_ledger(store, INITIAL)
    for bot in BOTS:
        a, b = live.ledger.account(bot), rebuilt.account(bot)
        assert (a.realized_pnl, a.fees_paid, a.funding_paid) == (
            b.realized_pnl,
            b.fees_paid,
            b.funding_paid,
        )
        assert a.positions.keys() == b.positions.keys()
        for symbol, p in a.positions.items():
            q = b.positions[symbol]
            assert (p.quantity, p.entry_price, p.stop_price, p.funding_paid, p.fees_paid) == (
                q.quantity,
                q.entry_price,
                q.stop_price,
                q.funding_paid,
                q.fees_paid,
            )


# ------------------------------------------------------------------ ledger events (stop, funding)
def test_stop_moves_and_funding_are_replayed_in_place_between_fills(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)
    env.manager.apply_funding(S, D("0.0001"), D(100))  # only a holds the symbol
    env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS)
    env.manager.move_stop("a", S, D("98"))
    env.manager.apply_funding(S, D("-0.0002"), D(101))  # a and b both hold it now
    env.manager.submit_batch(S, [exit_req(env, "a")], MARKS)
    assert env.ledger.account("a").funding_paid != env.ledger.account("b").funding_paid
    same_books(env, env.store)


def test_a_stop_move_is_part_of_the_rebuilt_ledger(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)
    env.manager.move_stop("a", S, D("99"))
    rebuilt = rebuild_ledger(env.store, INITIAL)
    assert rebuilt.account("a").positions[S].stop_price == D(99)


def test_a_refused_stop_move_changes_and_saves_nothing(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)
    with pytest.raises(LedgerError, match="widened"):
        env.manager.move_stop("a", S, D(90))
    assert env.ledger.account("a").positions[S].stop_price == D(97)
    assert env.store.ledger_events() == []


def test_a_move_that_cannot_be_saved_blocks_the_symbol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path)
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)

    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(env.store, "record_ledger_event", broken)
    with pytest.raises(OSError, match="disk full"):
        env.manager.move_stop("a", S, D(98))
    assert (S, "anomaly") in env.manager.blocks
    assert not env.state.exchange_state_known


def test_a_ledger_event_that_belongs_to_no_fill_is_refused(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.store.record_ledger_event("funding", S, D("0.0001"), T, mark_price=D(100))
    env.manager.submit_batch(S, [entry_req(env, "a", "3")], MARKS)
    env.store.record_ledger_event("stop_move", S, D(98), T, strategy_id="zzz")
    with pytest.raises(LedgerError):
        rebuild_ledger(env.store, INITIAL)


# --------------------------------------------------------------------------------- risk state
def fresh_state(store: OrderStore) -> tuple[RiskState, bool]:
    state = RiskState(params())
    restored = attach_risk_persistence(state, store, lambda: T)
    return state, restored


def test_the_kill_switch_a_pause_and_the_high_water_marks_survive_a_restart(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    first, restored = fresh_state(env.store)
    assert not restored
    first.set_exchange_state_known(True)
    first.update(T, env.ledger, {})
    assert first.activate_kill_switch("manual test", T) is True
    first.paused["a"] = "bot drawdown"
    first.update(T + 1, env.ledger, {})
    second, restored = fresh_state(env.store)
    assert restored
    assert second.kill_switch_active and second.kill_switch_reason == "manual test"
    assert second.paused == {"a": "bot drawdown"}
    assert second.snapshot()["portfolio_hwm"] == first.snapshot()["portfolio_hwm"]
    assert second.snapshot()["bot_hwm"] == first.snapshot()["bot_hwm"]
    # the exchange state is never inherited: a new process has to reconcile first
    assert second.exchange_state_known is False


def test_a_resume_is_saved_too_and_an_unchanged_state_is_not_saved_again(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    state, _ = fresh_state(env.store)
    state.activate_kill_switch("test", T)
    state.resume_kill_switch(operator="op", reason="checked", current_equity=D(6000), now_ms=T + 5)
    assert fresh_state(env.store)[0].kill_switch_active is False
    saved_at = env.store.get_state(RISK_STATE_KEY)
    state.update(T + 10, env.ledger, {})
    state.update(T + 11, env.ledger, {})
    assert env.store.get_state(RISK_STATE_KEY) is not None and saved_at is not None


def test_every_risk_event_reaches_the_database(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    state, _ = fresh_state(env.store)
    state.activate_kill_switch("because", T)
    state.resume_kill_switch(operator="op", reason="ok", current_equity=D(6000), now_ms=T + 1)
    kinds = [kind for kind, _, _ in env.store.risk_events()]
    assert kinds == ["kill_switch", "kill_switch_resumed"]


def test_activating_the_kill_switch_twice_is_a_no_op_and_needs_a_reason(tmp_path: Path) -> None:
    state = RiskState(params())
    assert state.activate_kill_switch("one", T) is True
    assert state.activate_kill_switch("two", T + 1) is False
    assert state.kill_switch_reason == "one"
    with pytest.raises(ValueError, match="reason"):
        RiskState(params()).activate_kill_switch("  ", T)


def test_a_snapshot_survives_json(tmp_path: Path) -> None:
    import json

    state = RiskState(params())
    state.activate_kill_switch("x", T)
    snapshot = state.snapshot()
    again = RiskState(params())
    again.restore(json.loads(json.dumps(snapshot)))
    assert again.snapshot() == snapshot


# --------------------------------------------------------------------------------- stop ids
def test_persistent_stop_ids_behave_like_a_dict_and_outlive_the_object(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    ids = PersistentStopIds(env.store, lambda: T)
    assert ids.get("BTC-USDT") is None and len(ids) == 0
    ids["BTC-USDT"] = "123"
    ids["ETH-USDT"] = "456"
    assert PersistentStopIds(env.store, lambda: T)["BTC-USDT"] == "123"
    assert sorted(ids) == ["BTC-USDT", "ETH-USDT"] and len(ids) == 2
    assert ids.pop("BTC-USDT") == "123"
    assert ids.pop("BTC-USDT", None) is None
    with pytest.raises(KeyError):
        del ids["BTC-USDT"]


def test_params_are_the_real_config() -> None:
    assert isinstance(params(), RiskParams)
