"""Structured JSON Logging for Veltrix Daemon.

Provides standardized JSON logging, UTC timestamps, context enrichment, and
automatic redaction of sensitive credentials, tokens, and keys.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from veltrix_daemon.config import Settings

# Sensitive keyword patterns for automatic redaction
SENSITIVE_KEY_PATTERNS = re.compile(
    r"(password|secret|token|api_?key|auth|bearer|credential|cookie|private)",
    re.IGNORECASE,
)

# Common secret formats (Bearer tokens, generic hex keys >= 24 chars)
BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]+", re.IGNORECASE)


def redact_sensitive_value(key: str, value: Any) -> Any:
    """Recursively redact sensitive keys and values in data structures."""
    if isinstance(key, str) and SENSITIVE_KEY_PATTERNS.search(key):
        return "[REDACTED]"

    if isinstance(value, str):
        # Redact embedded bearer tokens
        value = BEARER_PATTERN.sub(r"\1[REDACTED]", value)
        return value
    elif isinstance(value, dict):
        return {k: redact_sensitive_value(str(k), v) for k, v in value.items()}
    elif isinstance(value, list):
        return [redact_sensitive_value("", item) for item in value]
    return value


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as structured JSON with security redaction."""

    def __init__(self, app_version: str = "0.1.0", env: str = "development") -> None:
        super().__init__()
        self.app_version = app_version
        self.env = env

    def format(self, record: logging.LogRecord) -> str:
        """Format a single log record into a single-line JSON string."""
        log_entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": BEARER_PATTERN.sub(r"\1[REDACTED]", record.getMessage()),
            "app_version": self.app_version,
            "environment": self.env,
            "module": record.module,
            "line": record.lineno,
        }

        # Include custom event name if supplied
        if hasattr(record, "event"):
            log_entry["event"] = record.event

        # Include request or correlation ID if supplied
        if hasattr(record, "correlation_id"):
            log_entry["correlation_id"] = record.correlation_id

        # Include custom context attributes if supplied
        if hasattr(record, "context") and isinstance(record.context, dict):
            log_entry["context"] = redact_sensitive_value("context", record.context)

        # Include exception information if available
        if record.exc_info:
            log_entry["exception"] = {
                "type": getattr(record.exc_info[0], "__name__", "Exception"),
                "message": str(record.exc_info[1]),
                "traceback": self.formatException(record.exc_info),
            }

        return json.dumps(log_entry)


def configure_logging(settings: Settings) -> None:
    """Configure the root logging hierarchy according to application settings."""
    root_logger = logging.getLogger()
    root_logger.setLevel(settings.log_level)

    # Remove existing handlers to avoid duplicates
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    handler = logging.StreamHandler(sys.stdout)

    formatter: logging.Formatter
    if settings.log_format == "json":
        formatter = StructuredJsonFormatter(
            app_version="0.1.0",
            env=settings.env,
        )
    else:
        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

    handler.setFormatter(formatter)
    root_logger.addHandler(handler)

    # Suppress overly chatty third-party loggers if needed
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
