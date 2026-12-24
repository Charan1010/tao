"""Structured logging with per-run context and secret redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

_CONTEXT_FIELDS = ("episode_id", "revision", "run_id", "mode", "stage", "scene_id")
_log_context: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "log_context", default=None
)

_REDACTIONS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?[^\s,'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(api[-_]?key\s*[:=]\s*)[^\s,'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(ocp-apim-subscription-key\s*[:=]\s*)[^\s,'\"]+"), r"\1[REDACTED]"),
    # SAS tokens and any signed query string
    (re.compile(r"(?i)([?&](sig|se|sv|sp|skoid|sktid|code|token)=)[^&\s'\"]+"), r"\1[REDACTED]"),
)


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


@contextmanager
def log_context(**fields: object) -> Iterator[None]:
    current = dict(_log_context.get() or {})
    current.update({k: str(v) for k, v in fields.items() if v is not None})
    token = _log_context.set(current)
    try:
        yield
    finally:
        _log_context.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        ctx = _log_context.get() or {}
        payload.update({k: ctx[k] for k in _CONTEXT_FIELDS if k in ctx})
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # HTTP clients log full request URLs at INFO; keep them quiet so signed URLs never reach logs.
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
