"""The Sprint 10 live check (scripts/vst_ops_check.py) run against the fake exchange.

Proves the script's own flow (startup, kill switch with a vanished stop, restart from the database,
resume, supervisor tick, exit, clean-up) before any live order. It does not prove that VST behaves
like the fake.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.store import OrderStore
from tests.execution.fake_bingx import FakeBingX
from tests.execution.test_e2e_script import fake_exchange, risk_params

D = Decimal
ROOT = Path(__file__).resolve().parents[2]
SYMBOL = "BTC-USDT"
RULES = InstrumentRules(SYMBOL, 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))


@pytest.fixture(scope="module")
def script() -> ModuleType:
    # the e2e script is imported by this one under the name vst_e2e_demo
    for name in ("vst_e2e_demo", "vst_ops_check"):
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules["vst_ops_check"]


def build(script: ModuleType, tmp_path: Path, fake: FakeBingX, *, one_way: bool = True):  # noqa: ANN202
    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(fake),
        clock_ms=lambda: fake.now_ms,
        min_interval_s=0.0,
        read_attempts=1,
    )
    api = BingXVSTTradingApi("key", "secret", http=http, permit_writes=True)
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'ops.db').as_posix()}")
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    probes = script.Probes(
        one_way=lambda: one_way,
        exchange_rules=lambda: {SYMBOL: RULES},
        last_price=lambda: fake.prices[SYMBOL],
        last_bar_open_ms=lambda: script.e2e.now_ms() - 3_600_000 - 60_000,
    )
    return script.Flow(api, probes, RULES, risk_params(), store), api


def test_the_whole_flow_passes_on_the_fake(script: ModuleType, tmp_path: Path) -> None:
    fake = fake_exchange()
    flow, _api = build(script, tmp_path, fake)
    completed, flat = script.run_flow(flow)
    failed = [(n, d) for n, ok, d in flow.checks if not ok]
    assert failed == []
    assert completed and flat
    assert fake.positions.get(SYMBOL, D(0)) == 0
    assert not [o for o in fake.orders.values() if o.type == "STOP_MARKET" and o.status == "NEW"]
    # the stop was cancelled on purpose and the kill-switch workflow put it back
    placed = [r for r in fake.requests if r[0] == "POST" and r[1].endswith("/trade/order")]
    assert len(placed) >= 3  # entry, the replacement stop, exit


def test_startup_that_fails_aborts_before_any_order(script: ModuleType, tmp_path: Path) -> None:
    fake = fake_exchange()
    flow, _api = build(script, tmp_path, fake, one_way=False)
    completed, flat = script.run_flow(flow)
    assert not completed and flat
    assert not [r for r in fake.requests if r[0] == "POST" and r[1].endswith("/trade/order")]


def test_the_script_cap_stops_an_entry_that_is_too_large(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = fake_exchange()
    flow, _api = build(script, tmp_path, fake)
    # below the smallest tradable size (0.0001), so any approved entry exceeds the cap
    monkeypatch.setattr(script.e2e, "MAX_QUANTITY_PER_BOT", D("0.00005"))
    completed, flat = script.run_flow(flow)
    assert not completed and flat
    assert not [r for r in fake.requests if r[0] == "POST" and r[1].endswith("/trade/order")]


def test_the_telegram_test_sends_one_message_and_leaks_nothing(
    script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    module = script
    original = module.TelegramAlertSink
    module.TelegramAlertSink = lambda token, chat: original(
        token, chat, transport=httpx.MockTransport(handler)
    )
    try:
        assert module.send_telegram_test("123:secret-token", "42") is True
    finally:
        module.TelegramAlertSink = original
    assert len(sent) == 1 and sent[0].url.host == "api.telegram.org"
    assert "secret-token" not in capsys.readouterr().out
