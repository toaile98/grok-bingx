from decimal import Decimal

import pytest

from hedge_fund.portfolio.ledger import LedgerError, PortfolioLedger

D = Decimal
T = 1_700_000_000_000
MARKS = {"BTC-USDT": D(100), "ETH-USDT": D(50)}


def make() -> PortfolioLedger:
    return PortfolioLedger({"a": D(2000), "b": D(2000)})


def open_long(ledger: PortfolioLedger, sid: str = "a", qty: str = "10", price: str = "100") -> None:
    ledger.apply_fill(
        sid, "BTC-USDT", D(qty), D(price), D("0.5"), T, stop_price=D("90"), risk_budget=D(20)
    )


def test_open_charges_fee_and_equity_follows_mark() -> None:
    ledger = make()
    open_long(ledger)
    account = ledger.account("a")
    assert account.fees_paid == D("0.5")
    assert account.equity(MARKS) == D(2000) - D("0.5")  # mark equals entry
    assert account.equity({"BTC-USDT": D(105)}) == D(2000) - D("0.5") + D(50)


def test_opening_needs_a_stop_and_a_budget_on_the_loss_side() -> None:
    ledger = make()
    with pytest.raises(LedgerError):
        ledger.apply_fill("a", "BTC-USDT", D(1), D(100), D(0), T)
    with pytest.raises(LedgerError):
        ledger.apply_fill(
            "a", "BTC-USDT", D(1), D(100), D(0), T, stop_price=D(110), risk_budget=D(1)
        )
    with pytest.raises(LedgerError):
        ledger.apply_fill(
            "a", "BTC-USDT", D(-1), D(100), D(0), T, stop_price=D(90), risk_budget=D(1)
        )


def test_partial_fills_of_one_entry_average_the_price() -> None:
    ledger = make()
    open_long(ledger, qty="4", price="100")
    ledger.apply_fill("a", "BTC-USDT", D(6), D(101), D("0.5"), T + 1)
    position = ledger.account("a").positions["BTC-USDT"]
    assert position.quantity == D(10)
    assert position.entry_price == D("100.6")
    assert position.fees_paid == D(1)


def test_full_close_realizes_pnl_and_reconciles_equity() -> None:
    ledger = make()
    open_long(ledger)
    trade = ledger.apply_fill("a", "BTC-USDT", D(-10), D(108), D("0.6"), T + 1, reason="signal")
    assert trade is not None
    assert trade.gross_pnl == D(80)
    assert trade.fees == D("1.1")
    assert trade.net_pnl == D("78.9")
    account = ledger.account("a")
    assert "BTC-USDT" not in account.positions
    assert account.equity({}) == D(2000) + trade.net_pnl


def test_partial_close_splits_fees_funding_and_budget_pro_rata() -> None:
    ledger = make()
    open_long(ledger)
    ledger.apply_funding("BTC-USDT", D("0.001"), D(100))  # long pays 1.0
    trade = ledger.apply_fill("a", "BTC-USDT", D(-4), D(110), D("0.2"), T + 1)
    assert trade is not None
    assert trade.fees == D("0.5") * D("0.4") + D("0.2")
    assert trade.funding == D("0.4")
    assert trade.risk_budget == D(8)
    left = ledger.account("a").positions["BTC-USDT"]
    assert left.quantity == D(6)
    assert left.funding_paid == D("0.6")
    assert left.risk_budget == D(12)


def test_a_fill_cannot_flip_or_exceed_the_bots_own_position() -> None:
    ledger = make()
    open_long(ledger, qty="5")
    with pytest.raises(LedgerError):
        ledger.apply_fill("a", "BTC-USDT", D(-6), D(100), D(0), T + 1)


def test_bots_never_close_each_others_positions() -> None:
    ledger = make()
    open_long(ledger, "a")
    # bot b has no position, so a sell is a NEW short for b, never a close of a's long
    ledger.apply_fill("b", "BTC-USDT", D(-3), D(100), D(0), T, stop_price=D(110), risk_budget=D(5))
    assert ledger.account("a").positions["BTC-USDT"].quantity == D(10)
    assert ledger.net_quantity("BTC-USDT") == D(7)


def test_funding_signs_and_sum_equals_exchange_charge_on_net() -> None:
    ledger = make()
    open_long(ledger, "a", qty="10")
    ledger.apply_fill("b", "BTC-USDT", D(-4), D(100), D(0), T, stop_price=D(110), risk_budget=D(5))
    total = ledger.apply_funding("BTC-USDT", D("0.0001"), D(100))
    assert ledger.account("a").funding_paid == D("0.1")  # long pays
    assert ledger.account("b").funding_paid == D("-0.04")  # short receives
    assert total == D("0.0001") * D(100) * ledger.net_quantity("BTC-USDT")


def test_move_stop_only_tightens() -> None:
    ledger = make()
    open_long(ledger)
    ledger.move_stop("a", "BTC-USDT", D(95))
    with pytest.raises(LedgerError):
        ledger.move_stop("a", "BTC-USDT", D(92))
    ledger.apply_fill("b", "BTC-USDT", D(-1), D(100), D(0), T, stop_price=D(110), risk_budget=D(5))
    ledger.move_stop("b", "BTC-USDT", D(105))
    with pytest.raises(LedgerError):
        ledger.move_stop("b", "BTC-USDT", D(108))
    with pytest.raises(LedgerError):
        ledger.move_stop("a", "ETH-USDT", D(1))


def test_missing_mark_fails_closed() -> None:
    ledger = make()
    open_long(ledger)
    with pytest.raises(LedgerError):
        ledger.equity({})
    with pytest.raises(LedgerError):
        ledger.gross_notional({"BTC-USDT": D(0)})


def test_portfolio_exposure_measures() -> None:
    ledger = make()
    open_long(ledger, "a", qty="10")
    ledger.apply_fill("b", "BTC-USDT", D(-4), D(100), D(0), T, stop_price=D(110), risk_budget=D(5))
    ledger.apply_fill("b", "ETH-USDT", D(-20), D(50), D(0), T, stop_price=D(55), risk_budget=D(5))
    assert ledger.gross_notional(MARKS) == D(1000) + D(400) + D(1000)
    assert ledger.net_signed_notional(MARKS) == D(1000) - D(400) - D(1000)
    assert ledger.symbol_gross_notional("BTC-USDT", MARKS) == D(1400)
    assert ledger.symbol_gross_notional("ETH-USDT", MARKS) == D(1000)


def test_ledger_needs_positive_accounts() -> None:
    with pytest.raises(LedgerError):
        PortfolioLedger({})
    with pytest.raises(LedgerError):
        PortfolioLedger({"a": D(0)})
    with pytest.raises(LedgerError):
        make().account("zzz")
