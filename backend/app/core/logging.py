"""Structured JSON logging with correlation-id propagation and payload redaction."""
from __future__ import annotations

import contextvars
import logging
import re
import sys
from typing import Any

from pythonjsonlogger.json import JsonFormatter

correlation_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("correlation_id", default=None)

# Keys whose values must never reach logs or telemetry.
_SENSITIVE_KEYS = {"password", "token", "access_token", "authorization", "api_key", "secret", "card_number", "pan", "cvv"}
_PAN_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        # Keys are redacted too: a card number sent as a JSON key must not survive into storage or logs.
        return {_PAN_RE.sub("[REDACTED_PAN]", str(k)): ("***" if str(k).lower() in _SENSITIVE_KEYS else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _PAN_RE.sub("[REDACTED_PAN]", value)
    return value


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = correlation_id_var.get()
        for key, val in list(record.__dict__.items()):
            if key.lower() in _SENSITIVE_KEYS:
                record.__dict__[key] = "***"
            elif isinstance(val, (dict, list)):
                record.__dict__[key] = redact(val)
        if isinstance(record.msg, str):
            record.msg = _PAN_RE.sub("[REDACTED_PAN]", record.msg)
        return True


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter("%(asctime)s %(levelname)s %(name)s %(message)s %(correlation_id)s"))
    handler.addFilter(ContextFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for noisy in ("sqlalchemy.engine", "httpx", "aiosqlite", "asyncio", "azure", "uamqp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
