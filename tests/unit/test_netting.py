from decimal import Decimal

import pytest

from hedge_fund.portfolio.ledger import PortfolioLedger
from hedge_fund.portfolio.netting import (
    ExchangeStop,
    NetAllocation,
    allocate_exchange_stop_trigger,
    allocate_net_fill,
    plan_stop_update,
    reconciles,
    target_exchange_stop,
)

D = Decimal
T = 1_700_000_000_000
STEP = D("0.001")
S = "BTC-USDT"


def alloc(
    requests: dict[str, Decimal], filled: str, fee: str = "0", price: str = "100"
) -> NetAllocation:
    return allocate_net_fill(
        requests,
        external_filled=D(filled),
        external_avg_price=D(price),
        exchange_fee=D(fee),
        reference_price=D(100),
        slippage_rate=D("0.001"),
        taker_fee_rate=D("0.0005"),
        quantity_step=STEP,
    )


def test_opposite_requests_cross_internally_and_only_the_net_goes_out() -> None:
    result = alloc({"a": D(3), "b": D(-1)}, filled="2", fee="0.1", price="101")
    assert result.cross_quantity == D(1)
    assert result.external_quantity == D(2)
    internal = [x for x in result.allocations if x.internal]
    external = [x for x in result.allocations if not x.internal]
    assert sorted((x.strategy_id, x.signed_quantity) for x in internal) == [("a", 1), ("b", -1)]
    assert [(x.strategy_id, x.signed_quantity, x.price, x.fee) for x in external] == [
        ("a", D(2), D(101), D("0.1"))
    ]
    # internal fills carry adverse slippage on both sides
    prices = {x.strategy_id: x.price for x in internal}
    assert prices["a"] == D("100.1") and prices["b"] == D("99.9")


def test_cash_reconciliation_identity() -> None:
    result = alloc({"a": D(3), "b": D(-1)}, filled="2", fee="0.1", price="101")
    bot_cash = sum((-x.signed_quantity * x.price - x.fee for x in result.allocations), D(0))
    exchange_cash = -D(2) * D(101) - D("0.1")
    assert bot_cash + result.system_residual == exchange_cash
    # residual: 2 * slippage * ref * cross + fees charged to bots - fee paid to the exchange
    internal_fees = sum((x.fee for x in result.allocations if x.internal), D(0))
    assert result.system_residual == D(2) * D("0.001") * D(100) * D(1) + internal_fees


def test_fully_crossed_requests_need_no_exchange_order() -> None:
    result = alloc({"a": D(2), "b": D(-2)}, filled="0")
    assert result.external_quantity == D(0)
    assert all(x.internal for x in result.allocations)
    assert sum((x.signed_quantity for x in result.allocations), D(0)) == D(0)


def test_net_sell_side_mirror() -> None:
    result = alloc({"a": D(-3), "b": D(1)}, filled="2")
    external = [x for x in result.allocations if not x.internal]
    assert [(x.strategy_id, x.signed_quantity) for x in external] == [("a", D(-2))]


def test_partial_fills_are_cumulative_and_add_up_exactly() -> None:
    requests = {"a": D(2), "c": D(1)}
    first = alloc(requests, filled="2", fee="0.3")
    ext = {x.strategy_id: x for x in first.allocations if not x.internal}
    assert sum((x.signed_quantity for x in ext.values()), D(0)) == D(2)
    assert sum((x.fee for x in ext.values()), D(0)) == D("0.3")
    assert ext["a"].signed_quantity == D("1.334")  # remainder goes to the largest requester
    assert ext["c"].signed_quantity == D("0.666")
    full = alloc(requests, filled="3", fee="0.45")
    ext_full = {x.strategy_id: x.signed_quantity for x in full.allocations if not x.internal}
    assert ext_full == {"a": D(2), "c": D(1)}


def test_ties_go_to_the_lowest_strategy_id() -> None:
    result = alloc({"b": D(1), "a": D(1)}, filled="0.001")
    ext = [x for x in result.allocations if not x.internal]
    assert [(x.strategy_id, x.signed_quantity) for x in ext] == [("a", D("0.001"))]


def test_invalid_external_fill_is_refused() -> None:
    with pytest.raises(ValueError):
        alloc({"a": D(1)}, filled="2")
    with pytest.raises(ValueError):
        alloc({"a": D(1), "b": D(-1)}, filled="0", fee="0.1")
    with pytest.raises(ValueError):
        alloc({"a": D(1)}, filled="1", price="0")


def book() -> PortfolioLedger:
    ledger = PortfolioLedger({"a": D(2000), "b": D(2000), "c": D(2000)})
    ledger.apply_fill("a", S, D(3), D(100), D(0), T, stop_price=D(90), risk_budget=D(20))
    ledger.apply_fill("b", S, D(2), D(100), D(0), T, stop_price=D(94), risk_budget=D(20))
    ledger.apply_fill("c", S, D(-1), D(100), D(0), T, stop_price=D(104), risk_budget=D(20))
    return ledger


def test_exchange_stop_is_the_widest_stop_on_the_net_side() -> None:
    target = target_exchange_stop(book(), S)
    assert target == ExchangeStop(S, "LONG", D(90))  # c's short stop (104) is irrelevant


def test_exchange_stop_for_net_short_uses_highest_short_stop() -> None:
    ledger = PortfolioLedger({"a": D(2000), "b": D(2000)})
    ledger.apply_fill("a", S, D(-3), D(100), D(0), T, stop_price=D(106), risk_budget=D(20))
    ledger.apply_fill("b", S, D(-1), D(100), D(0), T, stop_price=D(103), risk_budget=D(20))
    assert target_exchange_stop(ledger, S) == ExchangeStop(S, "SHORT", D(106))


def test_no_exchange_stop_when_flat_and_stop_follows_composition() -> None:
    ledger = book()
    ledger.apply_fill("a", S, D(-3), D(100), D(0), T + 1)  # widest-stop bot exits
    assert target_exchange_stop(ledger, S) == ExchangeStop(S, "LONG", D(94))
    ledger.apply_fill("b", S, D(-2), D(100), D(0), T + 2)
    ledger.apply_fill("c", S, D(1), D(100), D(0), T + 2)
    assert target_exchange_stop(ledger, S) is None


def test_stop_update_plan_chooses_none_place_cancel_or_replace() -> None:
    old = ExchangeStop(S, "LONG", D(90))
    new = ExchangeStop(S, "LONG", D(94))
    assert plan_stop_update(S, old, old).kind == "NONE"
    assert plan_stop_update(S, None, None).kind == "NONE"
    assert plan_stop_update(S, None, new).kind == "PLACE"
    assert plan_stop_update(S, old, None).kind == "CANCEL"
    assert plan_stop_update(S, old, new).kind == "REPLACE"


def test_the_target_stop_covers_the_whole_net_position() -> None:
    target = target_exchange_stop(book(), S)
    assert target is not None and target.quantity == D(4)  # 3 + 2 - 1


def test_a_stop_at_the_right_price_but_the_wrong_quantity_is_replaced() -> None:
    small = ExchangeStop(S, "LONG", D(90), D(2))
    whole = ExchangeStop(S, "LONG", D(90), D(4))
    assert small == whole  # quantity is not part of identity
    assert plan_stop_update(S, small, whole).kind == "REPLACE"
    assert plan_stop_update(S, whole, small).kind == "REPLACE"  # the position shrank
    assert plan_stop_update(S, whole, whole).kind == "NONE"
    # an unknown quantity (a gateway that cannot read it) never forces a replace by itself
    assert plan_stop_update(S, ExchangeStop(S, "LONG", D(90)), whole).kind == "NONE"


def test_triggered_exchange_stop_flattens_every_bot_and_splits_the_fee() -> None:
    ledger = book()
    assert reconciles(ledger, S, D(4))
    trades = allocate_exchange_stop_trigger(ledger, S, D(90), D("0.6"), T + 5)
    assert {t.strategy_id for t in trades} == {"a", "b", "c"}
    assert all(t.reason == "exchange_stop" for t in trades)
    assert sum((t.fees for t in trades), D(0)) == D("0.6")
    assert ledger.net_quantity(S) == 0
    assert reconciles(ledger, S, D(0))
    by_bot = {t.strategy_id: t.gross_pnl for t in trades}
    assert by_bot == {"a": D(-30), "b": D(-20), "c": D(10)}


def test_trigger_on_a_flat_symbol_is_a_no_op() -> None:
    assert allocate_exchange_stop_trigger(PortfolioLedger({"a": D(1)}), S, D(90), D(0), T) == []


@pytest.mark.parametrize(
    "requests",
    [
        {"a": D("3.333"), "b": D("-1.111"), "c": D("0.777"), "d": D("-0.5")},
        {"a": D("1"), "b": D("1"), "c": D("1"), "d": D("-2")},
        {"a": D("-7.001"), "b": D("2.002"), "c": D("3.003")},
        {"a": D("0.001")},
        {"a": D("5"), "b": D("-5")},
    ],
)
def test_a_full_fill_gives_every_bot_exactly_its_request_and_the_books_match_the_exchange(
    requests: dict[str, Decimal],
) -> None:
    net = sum(requests.values(), D(0))
    result = alloc(requests, filled=str(abs(net)), fee="0.07" if net else "0", price="102")
    per_bot: dict[str, Decimal] = {}
    for x in result.allocations:
        per_bot[x.strategy_id] = per_bot.get(x.strategy_id, D(0)) + x.signed_quantity
    assert per_bot == requests
    # what the exchange actually did equals the net of all bot allocations that went external
    external = sum((x.signed_quantity for x in result.allocations if not x.internal), D(0))
    assert external == net
    assert sum((x.fee for x in result.allocations if not x.internal), D(0)) == (
        D("0.07") if net else D(0)
    )


def test_increments_respect_capacity_and_add_up_exactly() -> None:
    from hedge_fund.portfolio.netting import allocate_increment

    capacity = {"a": D("0.001"), "b": D("0.001"), "c": D("0.001")}
    parts = allocate_increment(capacity, D("0.002"), STEP)
    assert sum(parts.values(), D(0)) == D("0.002")
    assert all(parts[k] <= capacity[k] for k in capacity)
    with pytest.raises(ValueError):
        allocate_increment(capacity, D("0.004"), STEP)
    with pytest.raises(ValueError):
        allocate_increment(capacity, D("-0.001"), STEP)


@pytest.mark.parametrize("pieces", [3, 7, 11, 40])
def test_many_partial_fills_never_take_quantity_back_and_end_at_the_requests(pieces: int) -> None:
    from hedge_fund.portfolio.netting import allocate_increment

    requests = {"a": D("3.333"), "b": D("1.111"), "c": D("0.777"), "d": D("2.002")}
    total = sum(requests.values(), D(0))
    remaining = dict(requests)
    given = {k: D(0) for k in requests}
    filled = D(0)
    for i in range(pieces):
        left = total - filled
        step_qty = left if i == pieces - 1 else (left / D(2)).quantize(STEP)
        parts = allocate_increment(remaining, step_qty, STEP)
        assert sum(parts.values(), D(0)) == step_qty
        for key, part in parts.items():
            assert part >= 0
            given[key] += part
            remaining[key] -= part
            assert remaining[key] >= 0
        filled += step_qty
    assert given == requests
