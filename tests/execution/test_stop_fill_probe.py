"""The stop-fill probe, run offline against the fake exchange.

The live script (scripts/vst_stop_fill_probe.py) places real VST orders only with its approval flag.
These tests drive the same ``probe`` function against ``FakeBingX`` and move the price by hand, so
every branch of the outcome table is exercised before anyone approves a live run.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.bingx_gateway import BingXVSTGateway
from tests.execution.fake_bingx import FakeBingX

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
SYMBOL = "BTC-USDT"
LAST = D(60000)
DISTANCE = D("0.001")  # stop at 59940
FIRE_PRICE = D(59_900)


@pytest.fixture(scope="module")
def probe_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "vst_stop_fill_probe", ROOT / "scripts" / "vst_stop_fill_probe.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vst_stop_fill_probe"] = module
    spec.loader.exec_module(module)
    return module


def build(fake: FakeBingX) -> tuple[BingXVSTTradingApi, BingXVSTGateway]:
    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(fake),
        clock_ms=lambda: fake.now_ms,
        min_interval_s=0.0,
        read_attempts=1,
    )
    api = BingXVSTTradingApi("key", "secret", http=http, permit_writes=True)
    return api, BingXVSTGateway(api, clock_ms=lambda: fake.now_ms)


def fresh() -> tuple[FakeBingX, BingXVSTTradingApi, BingXVSTGateway]:
    fake = FakeBingX()
    fake.set_price(SYMBOL, LAST)
    api, gateway = build(fake)
    return fake, api, gateway


def test_a_stop_that_fires_is_reported_once_and_the_position_is_flat(
    probe_script: ModuleType,
) -> None:
    fake, api, gateway = fresh()
    rec = probe_script.vv.Recorder()

    def move_price_on_poll_2(poll: int) -> None:
        if poll == 2:
            fake.set_price(SYMBOL, FIRE_PRICE, time_ms=1_700_000_100_000)

    result = probe_script.probe(
        gateway,
        api,
        rec,
        LAST,
        distance=DISTANCE,
        wait_s=60,
        tick_s=10,
        sleep=lambda _s: None,
        poll_hook=move_price_on_poll_2,
    )

    assert result["outcome"] == "fired_reported"
    assert result["fill"]["quantity"] == "0.0001"
    assert result["fill"]["price"] == "59900"
    assert result["stop_left_after_fire"] is False
    assert result["second_read_is_none"] is True
    assert result["stop_by_id"] is not None
    assert probe_script.vv._net(probe_script.vv._symbol_rows(api.positions(SYMBOL))) == 0
    assert D(result["stop_price"]) == D("59940")


def test_a_stop_that_fires_but_is_not_reported_is_called_not_reported(
    probe_script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, api, gateway = fresh()
    monkeypatch.setattr(gateway, "pop_stop_fill", lambda _symbol: None)
    rec = probe_script.vv.Recorder()

    def move_price(poll: int) -> None:
        if poll == 1:
            fake.set_price(SYMBOL, FIRE_PRICE, time_ms=1_700_000_100_000)

    result = probe_script.probe(
        gateway,
        api,
        rec,
        LAST,
        distance=DISTANCE,
        wait_s=60,
        tick_s=10,
        sleep=lambda _s: None,
        poll_hook=move_price,
    )

    assert result["outcome"] == "fired_not_reported"
    assert result["fill"] is None
    assert result["stop_by_id"] is not None  # the raw order is still recorded for the evidence


def test_a_stop_that_never_fires_is_reported_as_not_fired(probe_script: ModuleType) -> None:
    fake, api, gateway = fresh()
    rec = probe_script.vv.Recorder()
    result = probe_script.probe(
        gateway,
        api,
        rec,
        LAST,
        distance=DISTANCE,
        wait_s=30,
        tick_s=10,
        sleep=lambda _s: None,
    )

    assert result["outcome"] == "not_fired"
    assert len(result["polls"]) == 3
    assert all(p["stop_open"] for p in result["polls"])
    assert all(not p["flat"] for p in result["polls"])
    assert "fill" not in result


def test_clean_up_after_a_stop_that_did_not_fire_leaves_the_account_flat(
    probe_script: ModuleType,
) -> None:
    fake, api, gateway = fresh()
    rec = probe_script.vv.Recorder()
    probe_script.probe(
        gateway,
        api,
        rec,
        LAST,
        distance=DISTANCE,
        wait_s=20,
        tick_s=10,
        sleep=lambda _s: None,
    )
    assert probe_script.vv.cleanup(api, rec, "probe") is True
    assert probe_script.vv._net(probe_script.vv._symbol_rows(api.positions(SYMBOL))) == 0
    assert [r for r in api.open_orders(SYMBOL) if r.get("type") == "STOP_MARKET"] == []


def test_an_entry_that_does_not_fill_stops_before_any_stop_is_placed(
    probe_script: ModuleType,
) -> None:
    fake, api, gateway = fresh()
    fake.submit_script.append("reject")
    rec = probe_script.vv.Recorder()
    result = probe_script.probe(
        gateway,
        api,
        rec,
        LAST,
        distance=DISTANCE,
        wait_s=30,
        tick_s=10,
        sleep=lambda _s: None,
    )
    assert result["outcome"] == "entry_rejected"
    assert "scripted rejection" in result["error"]
    assert "polls" not in result
    assert "stop_order_id" not in result
    assert [r for r in api.open_orders(SYMBOL) if r.get("type") == "STOP_MARKET"] == []


@pytest.mark.parametrize("distance", ["0", "0.0001", "0.01"])
def test_distance_outside_the_allowed_band_is_refused_before_any_order(
    probe_script: ModuleType, distance: str
) -> None:
    fake, api, gateway = fresh()
    rec = probe_script.vv.Recorder()
    with pytest.raises(ValueError, match="distance"):
        probe_script.probe(
            gateway,
            api,
            rec,
            LAST,
            distance=D(distance),
            wait_s=30,
            tick_s=10,
            sleep=lambda _s: None,
        )
    assert fake.requests == []  # refused before anything was sent


def test_wait_longer_than_the_limit_is_refused(probe_script: ModuleType) -> None:
    fake, api, gateway = fresh()
    rec = probe_script.vv.Recorder()
    with pytest.raises(ValueError, match="wait"):
        probe_script.probe(
            gateway,
            api,
            rec,
            LAST,
            distance=DISTANCE,
            wait_s=probe_script.MAX_WAIT_S + 1,
            tick_s=10,
            sleep=lambda _s: None,
        )


def test_the_probe_script_names_only_the_allowed_order_endpoints(
    probe_script: ModuleType,
) -> None:
    source = (ROOT / "scripts" / "vst_stop_fill_probe.py").read_text(encoding="utf-8")
    assert "/openApi/swap/v2/trade/order" not in source  # only the trading module names it
    for forbidden in ("closeAllPositions", "allOpenOrders", "getVst", "trade/leverage"):
        assert forbidden not in source
    assert "permit_writes=approved" in source
    assert "--i-approve-vst-demo-orders" in source
