"""Sprint 2 check: signed READ-ONLY calls against the VST host.

Reads credentials from the local `.env` (never printed). Calls only GET endpoints:
balance, positions, position mode. Then runs two negative checks on purpose:
wrong secret (expect 100001) and missing API key (expect 100413).

Nothing here places, changes or cancels an order, leverage, margin or transfer.

Usage (WSL venv, repo root):
    python scripts/verify_vst_signed.py
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from hedge_fund.config.loader import load_env_settings  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient  # noqa: E402

MAX_PRINT = 1200


def _show(label: str, payload: object) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) > MAX_PRINT:
        text = text[:MAX_PRINT] + f"... (truncated, {len(text)} chars)"
    print(f"{label}: {text}")


def _expect_code(label: str, expected: int, call: Callable[[], object]) -> bool:
    try:
        call()
    except BingXAPIError as exc:
        ok = exc.code == expected
        print(f"{label}: code={exc.code} expected={expected} -> {'OK' if ok else 'MISMATCH'}")
        return ok
    except httpx.HTTPStatusError as exc:
        print(f"{label}: HTTP {exc.response.status_code} (no BingX code) -> MISMATCH")
        return False
    print(f"{label}: call succeeded unexpectedly -> MISMATCH")
    return False


def main() -> int:
    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2

    all_ok = True
    with BingXVSTClient() as public:
        server_ms = public.server_time_ms()
    print(f"server time (public): {server_ms}")

    try:
        with BingXVSTReadOnlyAccount(api_key, secret) as acct:
            print(f"clock offset vs exchange: {acct.sync_server_time()} ms")
            balance = acct.balance()
            _show("balance", balance)
            positions = acct.positions()
            if isinstance(positions, list):
                print(f"positions: {len(positions)} entries")
                for pos in positions[:10]:
                    _show(
                        "  position",
                        {
                            k: pos.get(k)
                            for k in (
                                "symbol",
                                "positionSide",
                                "positionAmt",
                                "avgPrice",
                                "unrealizedProfit",
                            )
                        },
                    )
            else:
                _show("positions", positions)
            mode = acct.position_mode()
            _show("position mode", mode)
            orders = acct.open_orders()
            if isinstance(orders, list):
                print(f"open orders: {len(orders)} entries")
                for order in orders[:10]:
                    _show(
                        "  order",
                        {
                            k: order.get(k)
                            for k in (
                                "symbol",
                                "side",
                                "positionSide",
                                "type",
                                "status",
                                "price",
                                "origQty",
                            )
                        },
                    )
            else:
                _show("open orders", orders)
        with BingXVSTClient() as rules_client:
            rules = rules_client.trading_rules("BTC-USDT", server_ms)
            _show("tradingRules BTC-USDT", rules)
    except BingXAPIError as exc:
        print(f"signed read FAILED: code={exc.code} msg={exc.msg}")
        all_ok = False
    except httpx.HTTPStatusError as exc:
        print(f"signed read FAILED: HTTP {exc.response.status_code}")
        all_ok = False

    print("--- negative checks (expected to fail) ---")
    with BingXVSTReadOnlyAccount(api_key, "wrong-secret-for-test") as bad_secret:
        all_ok &= _expect_code("wrong secret", 100001, bad_secret.balance)
    with BingXVSTReadOnlyAccount("", secret) as no_key:
        all_ok &= _expect_code("missing API key", 100413, no_key.balance)

    print("--- clock-skew recovery (local clock set 60 s behind on purpose) ---")
    skewed_now = int(time.time() * 1000) - 60_000
    try:
        with BingXVSTReadOnlyAccount(api_key, secret, clock_ms=lambda: skewed_now) as skewed:
            skewed.balance()
            offset = skewed.clock_offset_ms
        recovered = abs(offset - 60_000) < 5_000
        verdict = "OK" if recovered else "CHECK"
        print(f"balance call succeeded; learned offset {offset} ms -> {verdict}")
        all_ok &= recovered
    except BingXAPIError as exc:
        print(f"skewed call failed: code={exc.code} msg={exc.msg} -> MISMATCH")
        all_ok = False

    print("RESULT:", "ALL CHECKS PASSED" if all_ok else "SOME CHECKS FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
