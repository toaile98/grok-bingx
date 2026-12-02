"""Sprint 2 check: VST TEST order endpoint semantics. Creates no order (per BingX docs).

Sends signed POSTs to `/openApi/swap/v2/trade/order/test` with a BUY LIMIT on BTC-USDT priced
at 50% of the last price, so it could never fill if it were ever real. Two requests differ only
in the client-order-id parameter name (`clientOrderID` as documented, `clientOrderId` as another
project uses), to see which one the exchange records. Before and after, the script checks that no
open order and no position appeared. If either changed, it reports it.

Usage (WSL venv, repo root):
    python scripts/verify_vst_test_order.py
"""

from __future__ import annotations

import sys
import time
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from hedge_fund.config.loader import load_env_settings  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient  # noqa: E402
from hedge_fund.exchange.bingx_test_order import BingXVSTTestOrderValidator  # noqa: E402

SYMBOL = "BTC-USDT"
QUANTITY = "0.0001"  # BTC-USDT tradeMinQuantity on VST
ID_PARAM_NAMES = ("clientOrderID", "clientOrderId")


def _count(payload: object) -> int:
    if isinstance(payload, list):
        return len(payload)
    raise RuntimeError(f"unexpected payload shape: {type(payload).__name__}")


def main() -> int:
    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2

    with BingXVSTClient() as public:
        last = public.ticker(SYMBOL).last_price
    price = (last * Decimal("0.5")).quantize(Decimal("0.1"), rounding=ROUND_DOWN)
    print(f"{SYMBOL} last={last} test limit price={price} qty={QUANTITY}")

    with BingXVSTReadOnlyAccount(api_key, secret) as acct:
        acct.sync_server_time()
        before_orders = _count(acct.open_orders())
        before_positions = _count(acct.positions())
    print(f"before: open_orders={before_orders} positions={before_positions}")

    all_accepted = True
    with BingXVSTTestOrderValidator(api_key, secret) as validator:
        validator.sync_server_time()
        for name in ID_PARAM_NAMES:
            sent_id = f"s2{name[-2:].lower()}{int(time.time() * 1000)}"
            order = {
                "symbol": SYMBOL,
                "side": "BUY",
                "positionSide": "BOTH",
                "type": "LIMIT",
                "quantity": QUANTITY,
                "price": str(price),
                "timeInForce": "GTC",
                name: sent_id,
            }
            try:
                result = validator.validate(order)
            except BingXAPIError as exc:
                print(f"[{name}] rejected by validation: code={exc.code} msg={exc.msg}")
                all_accepted = False
                continue
            except httpx.HTTPStatusError as exc:
                print(f"[{name}] HTTP {exc.response.status_code}")
                all_accepted = False
                continue
            echoed = result.get("order", {}) if isinstance(result, dict) else {}
            print(
                f"[{name}] accepted. sent id={sent_id!r}; "
                f"echo clientOrderID={echoed.get('clientOrderID')!r} "
                f"clientOrderId={echoed.get('clientOrderId')!r}"
            )

    with BingXVSTReadOnlyAccount(api_key, secret) as acct:
        acct.sync_server_time()
        after_orders = _count(acct.open_orders())
        after_positions = _count(acct.positions())
    print(f"after:  open_orders={after_orders} positions={after_positions}")

    no_side_effect = after_orders == before_orders and after_positions == before_positions
    print(f"all test orders accepted={all_accepted}")
    print(f"no order or position created by the test calls: {no_side_effect}")
    return 0 if (all_accepted and no_side_effect) else 1


if __name__ == "__main__":
    raise SystemExit(main())
