import httpx
import pytest

from hedge_fund.exchange.environment_guard import (
    EnvironmentGuardError,
    GuardedTransport,
    assert_demo_environment,
    assert_vst_url,
    build_guarded_client,
)

VST = "https://open-api-vst.bingx.com"
PROD = "https://open-api.bingx.com"  # used only to prove rejection


def test_vst_urls_accepted() -> None:
    assert_vst_url(f"{VST}/openApi/swap/v2/server/time")
    assert_vst_url(f"{VST}:443/openApi/swap/v2/quote/price")
    assert_vst_url(httpx.URL(f"{VST}/x"))


@pytest.mark.parametrize(
    "url",
    [
        f"{PROD}/openApi/swap/v2/server/time",
        "http://open-api-vst.bingx.com/x",  # not https
        "https://open-api-vst.bingx.com.evil.com/x",  # suffix trick
        "https://evil.com/open-api-vst.bingx.com",  # path trick
        "https://open-api-vst.bingx.com@evil.com/x",  # userinfo trick
        "https://open-api-vst.bingx.com:8443/x",  # wrong port
        "https://open-api-vst.bingx.com./x",  # trailing dot
        "https://sub.open-api-vst.bingx.com/x",  # subdomain
        "ftp://open-api-vst.bingx.com/x",
        "https://127.0.0.1/x",
        "",
        "not a url",
    ],
)
def test_non_vst_urls_rejected(url: str) -> None:
    with pytest.raises(EnvironmentGuardError):
        assert_vst_url(url)


@pytest.mark.parametrize(
    ("app_env", "bingx_env"),
    [
        ("live", "vst"),
        ("prod", "vst"),
        ("demo", "live"),
        ("demo", "prod"),
        (None, "vst"),
        ("demo", None),
        ("DEMO", "vst"),
        ("demo", "VST"),
        ("", ""),
    ],
)
def test_only_demo_vst_environment_accepted(app_env: str | None, bingx_env: str | None) -> None:
    with pytest.raises(EnvironmentGuardError):
        assert_demo_environment(app_env, bingx_env)


def test_demo_vst_environment_accepted() -> None:
    assert_demo_environment("demo", "vst")


def test_transport_blocks_production_host_before_sending() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    client = build_guarded_client(httpx.MockTransport(handler))
    with pytest.raises(EnvironmentGuardError):
        client.get(f"{PROD}/openApi/swap/v2/server/time")
    assert sent == [], "request must never reach the inner transport"


def test_transport_allows_vst_host() -> None:
    client = build_guarded_client(
        httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": 1}))
    )
    assert client.get(f"{VST}/openApi/swap/v2/server/time").json() == {"ok": 1}


def test_redirect_to_other_host_is_not_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": f"{PROD}/steal"})

    client = build_guarded_client(httpx.MockTransport(handler))
    response = client.get(f"{VST}/x")
    assert response.status_code == 302  # returned as-is, never followed


def test_guarded_transport_validates_even_when_used_directly() -> None:
    transport = GuardedTransport(httpx.MockTransport(lambda r: httpx.Response(200)))
    with (
        httpx.Client(transport=transport, follow_redirects=True) as client,
        pytest.raises(EnvironmentGuardError),
    ):
        client.get(f"{PROD}/x")
