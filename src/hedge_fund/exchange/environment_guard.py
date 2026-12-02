"""Demo-only environment guard.

Defense in depth, not proof that a remote endpoint is a demo environment:

* only ``APP_ENV=demo`` and ``BINGX_ENV=vst`` are accepted;
* the VST host is a hardcoded allowlist - it is not read from YAML, CLI or env;
* the final request URL is verified at the HTTP *transport* layer immediately before sending;
* every failure raises :class:`EnvironmentGuardError` (fail closed).

There is deliberately no production URL anywhere in the source tree.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx

# The ONLY host this application may talk to. Hardcoded on purpose.
# BingX's skill reference also documents open-api-vst.bingx.pro as a GET-only fallback.
# It is NOT allowlisted yet: adding it is a safety-boundary change that needs explicit approval
# (see docs/api_verification.md, decision D-1).
VST_PRIMARY_BASE_URL = "https://open-api-vst.bingx.com"
ALLOWED_VST_HOSTS: frozenset[str] = frozenset({"open-api-vst.bingx.com"})
ALLOWED_SCHEME = "https"
ALLOWED_PORT = 443


class EnvironmentGuardError(RuntimeError):
    """Raised when environment or URL validation fails. Never catch and continue."""


def assert_demo_environment(app_env: str | None, bingx_env: str | None) -> None:
    """Accept only ``APP_ENV=demo`` and ``BINGX_ENV=vst`` (exact, case-sensitive)."""
    if app_env != "demo":
        raise EnvironmentGuardError(f"APP_ENV must be 'demo', got {app_env!r}")
    if bingx_env != "vst":
        raise EnvironmentGuardError(f"BINGX_ENV must be 'vst', got {bingx_env!r}")


def assert_demo_environment_from_mapping(env: Mapping[str, str]) -> None:
    assert_demo_environment(env.get("APP_ENV"), env.get("BINGX_ENV"))


def assert_vst_url(url: str | httpx.URL) -> None:
    """Fail closed unless ``url`` is an https URL on the allowlisted VST host."""
    raw = str(url)
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise EnvironmentGuardError(f"unparseable URL rejected: {raw!r}") from exc

    if parts.scheme != ALLOWED_SCHEME:
        raise EnvironmentGuardError(f"scheme {parts.scheme!r} rejected; only https is allowed")
    if parts.username is not None or parts.password is not None:
        raise EnvironmentGuardError("URL credentials (user@host) are rejected")
    if host is None or host not in ALLOWED_VST_HOSTS:
        raise EnvironmentGuardError(f"host {host!r} is not in the VST allowlist")
    if port is not None and port != ALLOWED_PORT:
        raise EnvironmentGuardError(f"port {port} rejected; only {ALLOWED_PORT} is allowed")


class GuardedTransport(httpx.BaseTransport):
    """httpx transport that validates every outgoing request URL before delegating.

    Because the check lives in the transport, it also covers redirects and any URL built
    anywhere else in the code base.
    """

    def __init__(self, inner: httpx.BaseTransport | None = None) -> None:
        self._inner: httpx.BaseTransport = inner if inner is not None else httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert_vst_url(request.url)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def build_guarded_client(
    inner: httpx.BaseTransport | None = None,
    *,
    timeout: float = 10.0,
) -> httpx.Client:
    """Create the only HTTP client the exchange adapter may use.

    Redirects are disabled; the guarded transport still validates every request.
    """
    return httpx.Client(
        transport=GuardedTransport(inner),
        timeout=timeout,
        follow_redirects=False,
    )
