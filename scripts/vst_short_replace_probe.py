"""Follow-up to the BTC-USDT stop replace of 2026-12-03 on a SHORT. THIS PLACES REAL ORDERS ON VST.

The incident: a SHORT stop move reported "stop replace did not happen (no change)" with no
exception. The reply's result fields were not read then (fixed in ``bingx_gateway.replace_stop``).
This probe checks the same move on VST with the code the Order Manager uses.

Without ``--i-approve-vst-demo-orders`` the script is read-only: it runs the preflight and prints
the plan. With the flag, for BTC-USDT at 0.0001 BTC (the VST minimum):
 1. sell 0.0001 BTC (open a SHORT) through the real ``BingXVSTGateway``;
 2. place one protective stop above the market (``OLD_DISTANCE``), a BUY closePosition stop;
 3. move it to a higher price (``NEW_DISTANCE``) through ``gateway.replace_stop``; every raw
    reply of the replace is recorded, with the exception if there was one;
 4. record the open orders and the stop as the gateway reads it back;
 5. clean-up in ``finally``: cancel our stops and close any position with reduce-only orders,
    then check that BTC-USDT is flat.

It never retries a write, never changes leverage, margin mode or position mode.

Usage (WSL venv, repo root):
    python scripts/vst_short_replace_probe.py                       # read-only plan
    python scripts/vst_short_replace_probe.py --i-approve-vst-demo-orders --out docs/evidence/x.json
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import ROUND_UP, Decimal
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
)
from hedge_fund.portfolio.netting import ExchangeStop  # noqa: E402

SYMBOL = vv.SYMBOL
QUANTITY = vv.QUANTITY
PRICE_STEP = Decimal("0.1")  # BTC-USDT pricePrecision 1
OLD_DISTANCE = Decimal("0.005")  # first stop 0.5% above the market
NEW_DISTANCE = Decimal("0.007")  # moved to 0.7% above the market
TAG = "short_replace"


def _above(last: Decimal, distance: Decimal) -> Decimal:
    return (last * (1 + distance)).quantize(PRICE_STEP, rounding=ROUND_UP)


def probe(
    gateway: BingXVSTGateway, api: BingXVSTTradingApi, rec: vv.Recorder, last: Decimal
) -> dict[str, Any]:
    replies: list[dict[str, Any]] = []
    real_replace = api.replace_close_position_stop

    def recording_replace(*args: Any, **kwargs: Any) -> Any:
        """Keeps the raw reply (or the error) of every replace the gateway sends."""
        try:
            reply = real_replace(*args, **kwargs)
        except Exception as exc:
            replies.append({"error": f"{type(exc).__name__}: {exc}"})
            raise
        replies.append({"reply": reply})
        return reply

    api.replace_close_position_stop = recording_replace  # type: ignore[method-assign]

    old_price = _above(last, OLD_DISTANCE)
    new_price = _above(last, NEW_DISTANCE)
    result: dict[str, Any] = {
        "last": str(last),
        "old_stop": str(old_price),
        "new_stop": str(new_price),
    }
    old = ExchangeStop(SYMBOL, "SHORT", old_price, QUANTITY)
    new = ExchangeStop(SYMBOL, "SHORT", new_price, QUANTITY)

    try:
        entry = gateway.submit_market_order(
            OrderRequest(f"vsts-{vv.RUN_ID}-entry", SYMBOL, "SELL", QUANTITY, False)
        )
    except GatewayRejectedError as exc:  # definitely not accepted: nothing to protect
        result["outcome"] = "entry_rejected"
        result["error"] = str(exc)
        return result
    result["entry_status"] = entry.status
    result["entry_filled"] = str(entry.filled_quantity)
    print(f"entry {entry.status} filled {entry.filled_quantity}; stops {old_price} -> {new_price}")
    if entry.status != "FILLED":
        result["outcome"] = "entry_not_filled"
        return result

    rec.run(f"{TAG}.positions_after_entry", lambda: api.positions(SYMBOL))
    gateway.place_stop(old)
    rec.run(f"{TAG}.open_orders_after_place", lambda: api.open_orders(SYMBOL))

    try:
        gateway.replace_stop(old, new)
        result["outcome"] = "replaced"
    except GatewayRejectedError as exc:
        result["outcome"] = "replace_refused"
        result["error"] = str(exc)
    except GatewayTimeoutError as exc:
        result["outcome"] = "replace_unknown"
        result["error"] = str(exc)
    print(f"replace: {result['outcome']}")

    result["replies"] = replies
    rec.run(f"{TAG}.open_orders_after_replace", lambda: api.open_orders(SYMBOL))
    rec.run(f"{TAG}.positions_after_replace", lambda: api.positions(SYMBOL))
    try:
        stop = gateway.get_stop(SYMBOL)
        result["stop_read_back"] = None if stop is None else str(stop.stop_price)
    except (GatewayRejectedError, GatewayTimeoutError) as exc:
        result["stop_read_back"] = f"unreadable: {exc}"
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
    print(
        f"{SYMBOL} last={last}; sell {QUANTITY} (SHORT), stop {OLD_DISTANCE:.2%} above, "
        f"move it to {NEW_DISTANCE:.2%} above"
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
            result.update(probe(gateway, api, rec, last))
        except (BingXAPIError, httpx.HTTPError, GatewayRejectedError, GatewayTimeoutError) as exc:
            result["outcome"] = "stopped"
            result["error"] = f"{type(exc).__name__}: {exc}"
            print(f"\nSTOPPED by {result['error']}")
        except ValueError as exc:
            result["outcome"] = "stopped"
            result["error"] = f"ValueError: {exc}"
            print(f"\nSTOPPED by {result['error']}")
        finally:
            result["flat"] = vv.cleanup(api, rec, TAG)

    result["steps"] = rec.steps
    print(f"\noutcome: {result.get('outcome')}; {SYMBOL} flat at the end: {result['flat']}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        print(f"report written to {args.out}")
    return 0 if result["flat"] and result.get("outcome") not in ("stopped", None) else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    return execute(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
