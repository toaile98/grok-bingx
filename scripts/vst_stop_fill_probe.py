"""Sprint 9 open item: how VST reports a protective stop that FIRED. THIS PLACES REAL ORDERS ON VST.

VST is the simulated environment (virtual money), but the orders are real orders on that exchange.
Without ``--i-approve-vst-demo-orders`` the script is read-only: it runs the preflight, reads the
price and prints the plan.

With the flag, for BTC-USDT at 0.0001 BTC (the VST minimum):
 1. buy 0.0001 BTC through the real ``BingXVSTGateway`` (the code the Order Manager uses);
 2. place one ``closePosition`` stop just below the market (``--distance``, default 0.1%);
 3. poll every ``--tick`` seconds for at most ``--wait`` seconds until the position is flat or the
    gateway reports a fill. The reading under test is ``gateway.pop_stop_fill``; the raw position,
    open orders and the stop order by its exchange id are recorded beside it;
 4. record the outcome (see below) and, if it fired, check that a second read reports nothing;
 5. the clean-up in ``finally`` cancels any stop still open and closes any position with reduce-only
    orders, then checks that BTC-USDT is flat.

Outcomes:
  fired_reported      the position went flat and the gateway reported exactly one fill
  fired_not_reported  the position went flat but the gateway reported no fill (the open item stays
                      open and the Order Manager must not assume a fill)
  not_fired           the stop was still open when time ran out (cancelled and closed)
  entry_rejected      the buy was definitely refused; nothing was bought, nothing to protect
  entry_not_filled    the buy did not end FILLED; nothing else was done
  stopped             an error (for example a timeout on a write) ended the run; clean-up ran

It never changes leverage, margin mode or position mode.

Usage (WSL venv, repo root):
    python scripts/vst_stop_fill_probe.py                       # read-only plan
    python scripts/vst_stop_fill_probe.py --i-approve-vst-demo-orders --out docs/evidence/x.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import httpx  # noqa: E402
import verify_vst_orders as vv  # noqa: E402

from hedge_fund.config.loader import load_env_settings  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient  # noqa: E402
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi  # noqa: E402
from hedge_fund.execution.bingx_gateway import BingXVSTGateway  # noqa: E402
from hedge_fund.execution.gateway import (  # noqa: E402
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
    StopFill,
)
from hedge_fund.portfolio.netting import ExchangeStop  # noqa: E402

SYMBOL = vv.SYMBOL
QUANTITY = vv.QUANTITY
PRICE_STEP = Decimal("0.1")
MIN_DISTANCE = Decimal("0.0005")
MAX_DISTANCE = Decimal("0.005")
MAX_WAIT_S = 1800.0
SETTLE_READS = 6  # extra reads after a flat position, before a fill is called unreported


def _stop_rows(rows: Any) -> list[dict[str, Any]]:
    return [r for r in (rows or []) if r.get("type") == "STOP_MARKET"]


def _stop_id(rows: Any) -> str | None:
    stops = _stop_rows(rows)
    if not stops:
        return None
    return str(stops[0].get("orderID") or stops[0].get("orderId"))


def _fill_dict(fill: StopFill | None) -> dict[str, str] | None:
    if fill is None:
        return None
    return {
        "quantity": str(fill.quantity),
        "price": str(fill.price),
        "fee": str(fill.fee),
        "time_ms": str(fill.time_ms),
    }


def probe(
    gateway: BingXVSTGateway,
    api: BingXVSTTradingApi,
    rec: vv.Recorder,
    last: Decimal,
    *,
    distance: Decimal,
    wait_s: float,
    tick_s: float,
    sleep: Callable[[float], None] = time.sleep,
    poll_hook: Callable[[int], None] = lambda _poll: None,
) -> dict[str, Any]:
    """Buy, protect, wait for the stop to fire or time to run out. Clean-up is the caller's job."""
    if not MIN_DISTANCE <= distance <= MAX_DISTANCE:
        raise ValueError(f"distance {distance} outside {MIN_DISTANCE}..{MAX_DISTANCE}")
    if not 0 < wait_s <= MAX_WAIT_S or tick_s <= 0:
        raise ValueError(f"wait must be 0-{MAX_WAIT_S:.0f} s and tick above 0")
    stop_price = (last * (1 - distance)).quantize(PRICE_STEP, rounding=ROUND_DOWN)
    buy_id = f"vstf-{vv.RUN_ID}-buy"

    result: dict[str, Any] = {
        "stop_price": str(stop_price),
        "last": str(last),
        "distance": str(distance),
    }
    try:
        entry = gateway.submit_market_order(OrderRequest(buy_id, SYMBOL, "BUY", QUANTITY, False))
    except GatewayRejectedError as exc:  # definitely not accepted: nothing to protect
        result["outcome"] = "entry_rejected"
        result["error"] = str(exc)
        return result
    result["entry_status"] = entry.status
    result["entry_filled"] = str(entry.filled_quantity)
    print(f"entry {entry.status} filled {entry.filled_quantity}; stop {stop_price} (last {last})")
    if entry.status != "FILLED":
        result["outcome"] = "entry_not_filled"
        return result

    gateway.place_stop(ExchangeStop(SYMBOL, "LONG", stop_price, QUANTITY))
    stop_id = _stop_id(api.open_orders(SYMBOL))
    result["stop_order_id"] = stop_id
    print(f"stop placed, exchange id {stop_id}")

    polls: list[dict[str, Any]] = []
    fill: StopFill | None = None
    flat = False
    total = max(1, math.ceil(wait_s / tick_s))
    for number in range(1, total + 1):
        poll_hook(number)
        sleep(tick_s)
        fill = gateway.pop_stop_fill(SYMBOL)
        flat = vv._net(vv._symbol_rows(api.positions(SYMBOL))) == 0
        stop_open = bool(_stop_rows(api.open_orders(SYMBOL)))
        polls.append(
            {
                "poll": number,
                "fill_reported": fill is not None,
                "flat": flat,
                "stop_open": stop_open,
            }
        )
        print(f"poll {number}: flat={flat} stop_open={stop_open} fill={fill is not None}")
        if fill is not None or flat:
            break
    result["polls"] = polls

    if fill is None and not flat:
        result["outcome"] = "not_fired"
        return result

    # The position can go flat a moment before the order shows FILLED (run 1 on 2026-12-03:
    # the first read after the flat position was None, the next read returned the fill). Keep
    # reading for a while before calling the fill unreported.
    late_reads = 0
    while fill is None and flat and late_reads < SETTLE_READS:
        sleep(tick_s)
        late_reads += 1
        fill = gateway.pop_stop_fill(SYMBOL)
        print(f"settle read {late_reads}: fill={fill is not None}")
    result["late_reads"] = late_reads

    result["fill"] = _fill_dict(fill)
    result["stop_by_id"] = (
        rec.run("stop_by_id", lambda: api.order(SYMBOL, order_id=stop_id)) if stop_id else None
    )
    result["stop_left_after_fire"] = gateway.get_stop(SYMBOL) is not None
    result["second_read_is_none"] = gateway.pop_stop_fill(SYMBOL) is None
    if fill is not None and flat:
        consistent = fill.quantity == QUANTITY and not result["stop_left_after_fire"]
        result["outcome"] = "fired_reported" if consistent else "fired_reported_inconsistent"
    elif flat:
        result["outcome"] = "fired_not_reported"
    else:
        result["outcome"] = "reported_but_position_open"
    return result


def execute(args: argparse.Namespace) -> int:
    approved: bool = args.i_approve_vst_demo_orders
    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2

    with BingXVSTReadOnlyAccount(api_key, secret) as account:
        account.sync_server_time()
        problems = vv.preflight(account)
    if problems:
        print("PREFLIGHT FAILED, nothing was sent:")
        for problem in problems:
            print(f"  - {problem}")
        return 3
    print(f"preflight ok: One-way mode, {SYMBOL} flat, no open {SYMBOL} orders")

    with BingXVSTClient() as public:
        last = public.ticker(SYMBOL).last_price
    distance = Decimal(args.distance)
    print(
        f"{SYMBOL} last={last}; buy {QUANTITY}, stop {distance:.2%} below, "
        f"poll every {args.tick}s for up to {args.wait}s"
    )
    if not approved:
        print("\nplan only. Re-run with --i-approve-vst-demo-orders to place the VST orders.")
        return 0

    rec = vv.Recorder()
    result: dict[str, Any] = {"symbol": SYMBOL, "run_id": vv.RUN_ID}
    with BingXVSTTradingApi(api_key, secret, permit_writes=approved) as api:
        api.sync_server_time()
        gateway = BingXVSTGateway(api)
        try:
            result.update(
                probe(
                    gateway,
                    api,
                    rec,
                    last,
                    distance=distance,
                    wait_s=float(args.wait),
                    tick_s=float(args.tick),
                )
            )
        except (BingXAPIError, httpx.HTTPError, GatewayRejectedError, GatewayTimeoutError) as exc:
            result["outcome"] = "stopped"
            result["error"] = f"{type(exc).__name__}: {exc}"
            print(f"\nSTOPPED by {result['error']}")
        except ValueError as exc:
            result["outcome"] = "stopped"
            result["error"] = f"ValueError: {exc}"
            print(f"\nSTOPPED by {result['error']}")
        finally:
            flat = vv.cleanup(api, rec, "probe")
            result["flat"] = flat

    result["steps"] = rec.steps
    print(f"\noutcome: {result.get('outcome')}; {SYMBOL} flat at the end: {result['flat']}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        print(f"report written to {args.out}")
    return 0 if result["flat"] and result.get("outcome") != "stopped" else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    parser.add_argument("--distance", default="0.001", help="stop below market, 0.0005-0.005")
    parser.add_argument("--wait", default="900", help="seconds to wait for the stop, max 1800")
    parser.add_argument("--tick", default="10", help="seconds between reads")
    parser.add_argument("--out", type=Path, default=None)
    return execute(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
