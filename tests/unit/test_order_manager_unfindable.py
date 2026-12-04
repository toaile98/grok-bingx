"""An order that the exchange filled but cannot be found by its client id is never rejected blindly.

Regression for incident I-7 (2026-12-03): an ETH-USDT short of 0.266 was filled on VST, the query
by client id returned nothing three times, and the order was marked REJECTED while the exchange
held the position. The fix: "not found" only counts as "not executed" when the exchange position
equals the sum of the external fills the books hold.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from hedge_fund.execution.states import OrderState
from tests.unit.test_order_manager import MARKS, S, entry_req, make_env

D = Decimal


def test_a_filled_order_that_cannot_be_queried_is_not_rejected(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["executed_but_unfindable"]
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    assert first.state == OrderState.UNKNOWN
    assert env.sim.net_position(S) == D(5)  # the exchange did fill it
    assert not env.ledger.account("a").positions  # the books do not know yet

    for _ in range(4):  # more than the three not-found answers that used to mean "rejected"
        report = env.manager.reconcile()
        assert not report.ok
        assert env.store.get(first.client_order_id).state == OrderState.UNKNOWN
        assert not env.state.exchange_state_known

    assert env.store.get(first.client_order_id).recon_attempts == 4
    assert any(kind == "anomaly" for _, kind in env.manager.blocks)
    assert not env.ledger.account("a").positions
    assert env.sim.calls.count(f"submit:{first.client_order_id}") == 1  # never retried


def test_the_symbol_is_blocked_so_nothing_else_is_sent_while_the_fill_is_unexplained(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["executed_but_unfindable"]
    env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    later = env.manager.submit_batch(S, [entry_req(env, "b", "2")], MARKS)
    assert later.state == OrderState.REJECTED
    assert any("blocked" in r or "unresolved" in r for r in later.reasons)


def test_a_not_found_order_is_still_rejected_when_the_exchange_has_no_position(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path)
    env.sim.submit_script = ["lost"]  # never reached the exchange: nothing to explain
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    for _ in range(3):
        env.manager.reconcile()
    assert env.store.get(first.client_order_id).state == OrderState.REJECTED
    assert env.sim.net_position(S) == 0


def test_an_unfindable_order_resolves_once_the_exchange_position_is_explained(
    tmp_path: Path,
) -> None:
    """If the position is later brought back to what the books hold (for example the operator
    closed the unexplained fill), the next reconciliation may end the order as REJECTED."""
    env = make_env(tmp_path)
    env.sim.submit_script = ["executed_but_unfindable"]
    first = env.manager.submit_batch(S, [entry_req(env, "a", "5")], MARKS)
    for _ in range(3):  # the not-found threshold: the order is UNKNOWN with an anomaly
        env.manager.reconcile()
    assert env.store.get(first.client_order_id).state == OrderState.UNKNOWN
    env.sim.positions[S] = D(0)  # flat on the exchange, nothing booked
    report = env.manager.reconcile()
    assert env.store.get(first.client_order_id).state == OrderState.REJECTED
    assert report.resolved_orders == [first.client_order_id]
