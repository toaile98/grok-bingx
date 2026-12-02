"""Sprint 9 check: what the VST order endpoints really do. THIS PLACES REAL ORDERS ON VST.

VST is the simulated environment, so the money is virtual, but the orders are real orders on that
exchange. The script therefore:

* refuses to place anything unless ``--i-approve-vst-demo-orders`` is given;
* works on one symbol only (BTC-USDT) and one minimum-size position (0.0001 BTC);
* aborts before the first order unless the account is in One-way mode and has no BTC-USDT position
  and no BTC-USDT open order (other symbols are never touched);
* always runs the clean-up in ``finally``: it cancels the stops it created and closes the position
  it opened with a reduce-only order, then checks that BTC-USDT is flat.

It records every raw response (sanitised: no credentials are ever in a response) so the fake
exchange in the tests can be replaced by observed shapes. It changes no leverage, margin mode or
position mode and never calls a transfer or VST-balance endpoint: the trading client has no such
method.

Usage (WSL venv, repo root):
    python scripts/verify_vst_orders.py                       # plan only, no order
    python scripts/verify_vst_orders.py --basic --i-approve-vst-demo-orders --out ...json
    ... --replace-test          # move a stop with cancelReplace (VST allows one stop per position)
    ... --with-stop-fill-test   # hold 2 lots, fire a 1-lot closePosition stop, see what happens
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from decimal import ROUND_DOWN, Decimal
from functools import partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from hedge_fund.config.loader import load_env_settings  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient  # noqa: E402
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi, Side  # noqa: E402

SYMBOL = "BTC-USDT"
QUANTITY = Decimal("0.0001")  # tradeMinQuantity on VST
PRICE_STEP = Decimal("0.1")  # BTC-USDT pricePrecision 1
RUN_ID = str(int(time.time()))[-8:]
TOTAL_SECONDS_LIMIT = 300


class Recorder:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    def run(self, name: str, call: Callable[[], Any]) -> Any:
        """Run one call, record the raw outcome, never raise (clean-up must still happen)."""
        entry: dict[str, Any] = {"step": name, "at_ms": int(time.time() * 1000)}
        result: Any = None
        try:
            result = call()
            entry["response"] = result
        except BingXAPIError as exc:
            entry["error"] = {"code": exc.code, "msg": exc.msg}
        except httpx.HTTPStatusError as exc:
            entry["error"] = {"http_status": exc.response.status_code}
        except httpx.TransportError as exc:
            entry["error"] = {"transport": type(exc).__name__}
        except Exception as exc:  # noqa: BLE001
            entry["error"] = {"violation_or_bug": f"{type(exc).__name__}: {exc}"}
        self.steps.append(entry)
        shown = json.dumps(entry.get("response", entry.get("error")), default=str)
        print(f"[{name}] {shown[:600]}{'...' if len(shown) > 600 else ''}")
        return result

    def failed(self, name: str) -> bool:
        return any(s["step"] == name and "error" in s for s in self.steps)


def _round_price(value: Decimal) -> Decimal:
    return value.quantize(PRICE_STEP, rounding=ROUND_DOWN)


def _symbol_rows(rows: Any) -> list[dict[str, Any]]:
    if isinstance(rows, dict) and isinstance(rows.get("orders"), list):
        rows = rows["orders"]
    return [r for r in (rows or []) if str(r.get("symbol", "")).upper() == SYMBOL]


def _order(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("order"), dict):
        return dict(data["order"])
    return dict(data) if isinstance(data, dict) else {}


def _net(rows: list[dict[str, Any]]) -> Decimal:
    total = Decimal(0)
    for row in rows:
        amount = Decimal(str(row.get("positionAmt", "0")))
        side = str(row.get("positionSide", "")).upper()
        total += -abs(amount) if side == "SHORT" else amount if side == "BOTH" else abs(amount)
    return total


def preflight(account: BingXVSTReadOnlyAccount) -> list[str]:
    problems: list[str] = []
    mode = account.position_mode()
    dual = mode.get("dualSidePosition") if isinstance(mode, dict) else None
    if str(dual).lower() != "false":
        problems.append(f"position mode must be One-way (dualSidePosition=false), got {dual!r}")
    positions = [
        p for p in (account.positions() or []) if str(p.get("symbol", "")).upper() == SYMBOL
    ]
    if any(Decimal(str(p.get("positionAmt", "0"))) != 0 for p in positions):
        problems.append(f"{SYMBOL} already has a position; close it in the BingX UI first")
    if account.open_orders(SYMBOL):
        problems.append(f"{SYMBOL} already has open orders; cancel them in the BingX UI first")
    return problems


def round_trip(api: BingXVSTTradingApi, rec: Recorder, tag: str, last: Decimal) -> None:
    """Buy the minimum size, protect it, replace the stop, then close. Records every response."""
    buy_id = f"vstv-{RUN_ID}-{tag}-buy"
    placed = rec.run(
        f"{tag}.market_buy",
        lambda: api.place_market_order(SYMBOL, "BUY", QUANTITY, buy_id, reduce_only=False),
    )
    del placed
    for attempt in range(1, 4):
        queried = rec.run(
            f"{tag}.query_buy.{attempt}", lambda: api.order(SYMBOL, client_order_id=buy_id)
        )
        if _order(queried).get("status") == "FILLED":
            break
        time.sleep(1.0)
    rec.run(f"{tag}.positions", lambda: api.positions(SYMBOL))
    rows = _safe(lambda: api.positions(SYMBOL))
    if rows is None or not _net(rows) > 0:
        print(f"[{tag}] no position after the buy; skipping protection steps")
        return

    far = _round_price(last * Decimal("0.80"))
    nearer = _round_price(last * Decimal("0.85"))
    first = rec.run(
        f"{tag}.stop_1", lambda: api.place_close_position_stop(SYMBOL, "SELL", far, QUANTITY)
    )
    rec.run(f"{tag}.open_orders_after_stop_1", lambda: api.open_orders(SYMBOL))
    second = rec.run(
        f"{tag}.stop_2_beside_stop_1",
        lambda: api.place_close_position_stop(SYMBOL, "SELL", nearer, QUANTITY),
    )
    rec.run(f"{tag}.open_orders_after_stop_2", lambda: api.open_orders(SYMBOL))
    first_id = _order(first).get("orderID") or _order(first).get("orderId")
    if first_id:
        rec.run(
            f"{tag}.cancel_stop_1",
            lambda: api.cancel_order(SYMBOL, order_id=str(first_id)),
        )
    rec.run(f"{tag}.open_orders_after_cancel_1", lambda: api.open_orders(SYMBOL))
    del second

    rec.run(
        f"{tag}.duplicate_client_id",
        lambda: api.place_market_order(SYMBOL, "BUY", QUANTITY, buy_id, reduce_only=False),
    )
    rec.run(
        f"{tag}.reduce_only_too_large",
        lambda: api.place_market_order(
            SYMBOL, "SELL", QUANTITY * 50, f"vstv-{RUN_ID}-{tag}-big", reduce_only=True
        ),
    )


def cleanup(api: BingXVSTTradingApi, rec: Recorder, tag: str) -> bool:
    """Cancel our stops and flatten BTC-USDT with reduce-only orders. True when flat afterwards."""
    open_orders = _safe(lambda: api.open_orders(SYMBOL))
    for row in [r for r in open_orders or [] if r.get("type") == "STOP_MARKET"]:
        order_id = str(row.get("orderID") or row.get("orderId"))
        rec.run(
            f"{tag}.cleanup_cancel_stop",
            partial(api.cancel_order, SYMBOL, order_id=order_id),
        )
    for attempt in range(3):
        rows = _safe(lambda: api.positions(SYMBOL))
        if rows is None:  # unreadable is not flat
            time.sleep(1.0)
            continue
        net = _net(rows)
        if net == 0:
            return True
        side: Side = "SELL" if net > 0 else "BUY"
        cid = f"vstv-{RUN_ID}-{tag}-close{attempt}"
        rec.run(
            f"{tag}.cleanup_close",
            partial(api.place_market_order, SYMBOL, side, abs(net), cid, reduce_only=True),
        )
        rec.run(f"{tag}.cleanup_query_close", partial(api.order, SYMBOL, client_order_id=cid))
        time.sleep(1.0)
    rows = _safe(lambda: api.positions(SYMBOL))
    return rows is not None and _net(rows) == 0


def _safe(call: Callable[[], Any]) -> Any:
    """The call's result, or None when it failed (never an empty list that looks like 'flat')."""
    try:
        return call()
    except (BingXAPIError, httpx.HTTPError):
        return None


def _buy(api: BingXVSTTradingApi, rec: Recorder, tag: str, suffix: str) -> None:
    cid = f"vstv-{RUN_ID}-{tag}-{suffix}"
    rec.run(
        f"{tag}.market_buy_{suffix}",
        lambda: api.place_market_order(SYMBOL, "BUY", QUANTITY, cid, reduce_only=False),
    )
    time.sleep(1.0)
    rec.run(f"{tag}.query_buy_{suffix}", lambda: api.order(SYMBOL, client_order_id=cid))


def replace_test(api: BingXVSTTradingApi, rec: Recorder, last: Decimal) -> None:
    """Move a stop with cancelReplace: what the response looks like, and what a stale id does."""
    tag = "replace"
    _buy(api, rec, tag, "buy")
    stop = rec.run(
        f"{tag}.stop_far",
        lambda: api.place_close_position_stop(
            SYMBOL, "SELL", _round_price(last * Decimal("0.80")), QUANTITY
        ),
    )
    first_id = str(_order(stop).get("orderID") or _order(stop).get("orderId"))
    rec.run(f"{tag}.open_orders_before", lambda: api.open_orders(SYMBOL))
    rec.run(
        f"{tag}.cancel_replace_1",
        lambda: api.replace_close_position_stop(
            SYMBOL, "SELL", first_id, _round_price(last * Decimal("0.85")), QUANTITY
        ),
    )
    after = rec.run(f"{tag}.open_orders_after_1", lambda: api.open_orders(SYMBOL))
    stops = [r for r in after or [] if r.get("type") == "STOP_MARKET"]
    if len(stops) == 1:
        second_id = str(stops[0].get("orderID") or stops[0].get("orderId"))
        rec.run(
            f"{tag}.cancel_replace_2",
            lambda: api.replace_close_position_stop(
                SYMBOL, "SELL", second_id, _round_price(last * Decimal("0.90")), QUANTITY
            ),
        )
        rec.run(f"{tag}.open_orders_after_2", lambda: api.open_orders(SYMBOL))
    rec.run(
        f"{tag}.cancel_replace_with_stale_id",
        lambda: api.replace_close_position_stop(
            SYMBOL, "SELL", first_id, _round_price(last * Decimal("0.70")), QUANTITY
        ),
    )
    rec.run(f"{tag}.open_orders_after_stale", lambda: api.open_orders(SYMBOL))


def stop_fill_test(api: BingXVSTTradingApi, rec: Recorder, last: Decimal) -> None:
    """Hold 2 lots, then fire a closePosition stop for 1 lot by placing it above the market.

    Answers: does the exchange accept such a stop, does ``closePosition`` close the whole position
    or only ``quantity``, and how is the fired stop reported by the order query.
    """
    tag = "firing"
    _buy(api, rec, tag, "a")
    _buy(api, rec, tag, "b")
    trigger = _round_price(last * Decimal("1.02"))
    stop = rec.run(
        f"{tag}.stop_above_market_qty_1_lot",
        lambda: api.place_close_position_stop(SYMBOL, "SELL", trigger, QUANTITY),
    )
    stop_id = _order(stop).get("orderID") or _order(stop).get("orderId")
    for attempt in range(1, 6):
        time.sleep(1.5)
        rows = rec.run(f"{tag}.positions.{attempt}", lambda: api.positions(SYMBOL))
        if rows is not None and _net(rows) == 0:
            break
    if stop_id:
        rec.run(f"{tag}.query_stop_by_order_id", lambda: api.order(SYMBOL, order_id=str(stop_id)))
    rec.run(f"{tag}.open_orders_after", lambda: api.open_orders(SYMBOL))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    parser.add_argument("--basic", action="store_true", help="buy, stop, duplicate id, close")
    parser.add_argument(
        "--replace-test", action="store_true", help="move a stop with cancelReplace"
    )
    parser.add_argument("--with-stop-fill-test", action="store_true", help="fire a stop on purpose")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2

    with BingXVSTClient() as public:
        last = public.ticker(SYMBOL).last_price
    print(f"{SYMBOL} last={last}; quantity={QUANTITY}; notional ~ {last * QUANTITY:.2f} USDT")

    with BingXVSTReadOnlyAccount(api_key, secret) as account:
        account.sync_server_time()
        problems = preflight(account)
    if problems:
        print("PREFLIGHT FAILED, nothing was sent:")
        for problem in problems:
            print(f"  - {problem}")
        return 3
    print("preflight ok: One-way mode, BTC-USDT flat, no open BTC-USDT orders")
    if not (args.basic or args.replace_test or args.with_stop_fill_test):
        print("nothing selected: choose --basic, --replace-test and/or --with-stop-fill-test")
        return 0
    if not args.i_approve_vst_demo_orders:
        print("plan only. Re-run with --i-approve-vst-demo-orders to place the VST demo orders.")
        return 0

    rec = Recorder()
    started = time.time()
    flat = False
    with BingXVSTTradingApi(api_key, secret, permit_writes=True) as api:
        api.sync_server_time()
        rec.run(
            "not_found_lookup", lambda: api.order(SYMBOL, client_order_id=f"vstv-{RUN_ID}-none")
        )
        flows: list[tuple[str, Callable[[], None]]] = []
        if args.basic:
            flows.append(("rt", lambda: round_trip(api, rec, "rt", last)))
        if args.replace_test:
            flows.append(("replace", lambda: replace_test(api, rec, last)))
        if args.with_stop_fill_test:
            flows.append(("firing", lambda: stop_fill_test(api, rec, last)))
        flat = True
        for tag, flow in flows:
            if not flat or time.time() - started > TOTAL_SECONDS_LIMIT:
                print(f"skipping {tag}: the previous step did not end flat, or time is up")
                continue
            try:
                flow()
            finally:
                flat = cleanup(api, rec, tag)
        rec.run("final.positions", lambda: api.positions(SYMBOL))
        rec.run("final.open_orders", lambda: api.open_orders(SYMBOL))

    print(f"\n{SYMBOL} flat at the end: {flat}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(
                {"symbol": SYMBOL, "run_id": RUN_ID, "flat": flat, "steps": rec.steps},
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        print(f"raw responses written to {args.out}")
    return 0 if flat else 1


if __name__ == "__main__":
    raise SystemExit(main())
