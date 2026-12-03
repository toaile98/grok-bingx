"""The end-to-end script (scripts/vst_e2e_demo.py) run against the fake exchange.

This proves the script's own logic (steps, checks, abort and clean-up) before any live order. It
does not prove that VST behaves like the fake: that is what the live run is for.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.config.models import RiskFile, RiskParams
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.store import OrderStore
from tests.execution.fake_bingx import FakeBingX

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
SYMBOL = "BTC-USDT"
RULES = InstrumentRules(SYMBOL, 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "vst_e2e_demo", ROOT / "scripts" / "vst_e2e_demo.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vst_e2e_demo"] = module
    spec.loader.exec_module(module)
    return module


def risk_params() -> RiskParams:
    raw = yaml.safe_load((ROOT / "config" / "risk.yaml").read_text(encoding="utf-8"))
    return RiskFile.model_validate(raw).risk


def build(script: ModuleType, tmp_path: Path, fake: FakeBingX) -> Any:
    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(fake),
        clock_ms=lambda: fake.now_ms,
        min_interval_s=0.0,
        read_attempts=1,
    )
    api = BingXVSTTradingApi("key", "secret", http=http, permit_writes=True)
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}")
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    public = SimpleNamespace(ticker=lambda symbol: SimpleNamespace(last_price=fake.prices[symbol]))
    return script.make_run(api, public, RULES, store, risk_params())


def fake_exchange() -> FakeBingX:
    fake = FakeBingX()
    fake.set_price(SYMBOL, D("59000"))
    return fake


def test_the_whole_script_completes_and_every_check_passes(
    script: ModuleType, tmp_path: Path
) -> None:
    fake = fake_exchange()
    run = build(script, tmp_path, fake)
    completed, flat = script.run_all(run)
    assert completed and flat
    run.final_checks(script.INITIAL)
    failed = [(n, d) for n, ok, d in run.checks if not ok]
    assert failed == []
    assert fake.positions.get(SYMBOL, D(0)) == 0
    assert not [o for o in fake.orders.values() if o.type == "STOP_MARKET" and o.status == "NEW"]
    # the fake, like VST, does not resize a stop by itself: the Order Manager has to do it
    growth = next(o for o in run.observations if o["step"] == "stop_quantity_after_growth")
    assert growth["follows"] is True and growth["stop_quantity"] == growth["position"]
    assert any(r[0] == "POST" and r[1].endswith("/cancelReplace") for r in fake.requests), (
        "the stop must have been resized with cancelReplace"
    )


def test_the_script_never_sends_more_than_its_cap(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # below the smallest tradable size (0.0001), so any approved entry exceeds the cap
    monkeypatch.setattr(script, "MAX_QUANTITY_PER_BOT", D("0.00005"))
    fake = fake_exchange()
    run = build(script, tmp_path, fake)
    completed, flat = script.run_all(run)
    assert not completed and flat
    assert not [r for r in fake.requests if r[0] == "POST" and r[1].endswith("/trade/order")]


def test_a_rejected_entry_aborts_the_run_and_leaves_nothing_behind(
    script: ModuleType, tmp_path: Path
) -> None:
    fake = fake_exchange()
    fake.submit_script = ["reject"]
    run = build(script, tmp_path, fake)
    completed, flat = script.run_all(run)
    assert not completed and flat
    assert fake.positions.get(SYMBOL, D(0)) == 0


def test_cleanup_flattens_what_a_failed_run_left_open(script: ModuleType, tmp_path: Path) -> None:
    fake = fake_exchange()
    run = build(script, tmp_path, fake)
    run.step_reconcile_empty()
    run.step_enter_a()
    assert fake.positions[SYMBOL] > 0
    assert script.vv.cleanup(run.api, script.vv.Recorder(), "test") is True
    assert fake.positions[SYMBOL] == 0
    assert not [o for o in fake.orders.values() if o.type == "STOP_MARKET" and o.status == "NEW"]
