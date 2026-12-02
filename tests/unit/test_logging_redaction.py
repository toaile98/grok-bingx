import io
import logging

from hedge_fund.monitoring.logging_setup import REDACTED, SecretRedactor, setup_logging


def test_registered_secret_is_redacted() -> None:
    r = SecretRedactor(["s3cr3t-value"])
    assert "s3cr3t-value" not in r.redact("key is s3cr3t-value here")


def test_signature_and_api_key_patterns_are_redacted() -> None:
    r = SecretRedactor()
    text = "GET /x?symbol=BTC&signature=abcdef123456&timestamp=1 X-BX-APIKEY: mykey123"
    out = r.redact(text)
    assert "abcdef123456" not in out
    assert "mykey123" not in out
    assert "symbol=BTC" in out
    assert REDACTED in out


def test_json_log_line_redacts_secrets_and_exceptions() -> None:
    stream = io.StringIO()
    setup_logging(secrets=["TOPSECRET"], handler=logging.StreamHandler(stream))
    log = logging.getLogger("t")
    log.info("using %s for auth", "TOPSECRET")
    try:
        raise RuntimeError("failed with TOPSECRET")
    except RuntimeError:
        log.exception("boom")
    output = stream.getvalue()
    assert "TOPSECRET" not in output
    assert '"level": "INFO"' in output
    assert "+00:00" in output  # UTC timestamps
