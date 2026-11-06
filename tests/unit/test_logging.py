"""Unit Tests for Structured JSON Logging and Sensitive Redaction."""

import json
import logging

from veltrix_daemon.logging import StructuredJsonFormatter, redact_sensitive_value


def test_structured_json_formatter_output() -> None:
    """Verify that StructuredJsonFormatter emits valid JSON with expected fields."""
    formatter = StructuredJsonFormatter(app_version="0.1.0", env="test")
    record = logging.LogRecord(
        name="test_logger",
        level=logging.INFO,
        pathname="test_logging.py",
        lineno=42,
        msg="Standard operational event",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    data = json.loads(formatted)

    assert data["level"] == "INFO"
    assert data["logger"] == "test_logger"
    assert data["message"] == "Standard operational event"
    assert data["app_version"] == "0.1.0"
    assert data["environment"] == "test"
    assert "timestamp" in data


def test_sensitive_value_redaction_in_dict() -> None:
    """Verify recursive redaction of sensitive credentials and tokens."""
    payload = {
        "user": "admin",
        "password": "supersecretpassword123",
        "api_key": "ibm-cloud-api-key-998877",
        "auth_token": "eyJhbGciOi...",
        "nested": {
            "client_secret": "xyz123abc",
            "safe_counter": 100,
        },
        "tags": ["env:prod", "role:admin"],
    }
    redacted = redact_sensitive_value("root", payload)

    assert redacted["user"] == "admin"
    assert redacted["password"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["auth_token"] == "[REDACTED]"
    assert redacted["nested"]["client_secret"] == "[REDACTED]"
    assert redacted["nested"]["safe_counter"] == 100


def test_bearer_token_redaction_in_messages() -> None:
    """Verify that Bearer tokens embedded in string messages are masked."""
    formatter = StructuredJsonFormatter(app_version="0.1.0", env="test")
    record = logging.LogRecord(
        name="test_logger",
        level=logging.WARNING,
        pathname="test_logging.py",
        lineno=100,
        msg="Failed auth with Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secretpayload",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    data = json.loads(formatted)

    assert "Bearer [REDACTED]" in data["message"]
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in data["message"]


def test_exception_logging_structure() -> None:
    """Verify that exception tracebacks are captured in JSON without crashing."""
    formatter = StructuredJsonFormatter(app_version="0.1.0", env="test")
    try:
        raise ValueError("Simulated database connection failure")
    except ValueError:
        import sys

        record = logging.LogRecord(
            name="test_logger",
            level=logging.ERROR,
            pathname="test_logging.py",
            lineno=120,
            msg="Database failure occurred",
            args=(),
            exc_info=sys.exc_info(),
        )
        formatted = formatter.format(record)
        data = json.loads(formatted)

        assert "exception" in data
        assert data["exception"]["type"] == "ValueError"
        assert "Simulated database connection failure" in data["exception"]["message"]
        assert "traceback" in data["exception"]
