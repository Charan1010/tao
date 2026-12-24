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

_SECRET_KEYS = (
    r"authorization|proxy-authorization|api[-_]?key|x-api-key|ocp-apim-subscription-key"
    r"|access[-_]?token|refresh[-_]?token|id[-_]?token|client[-_]?secret|password|passwd"
    r"|secret|account[-_]?key|shared[-_]?access[-_]?signature|sas[-_]?token"
    # Azure-specific names: SharedAccessKey (Service Bus/Event Hubs/IoT), primary/secondary keys,
    # subscription keys, connection strings, and env-style names such as AZURE_SPEECH_KEY,
    # AZURE_OPENAI_API_KEY or AZURE_CLIENT_SECRET (any `<prefix>_KEY/_SECRET/_TOKEN/_PASSWORD`).
    r"|shared[-_]?access[-_]?key|(?:primary|secondary)[-_]?key|subscription[-_]?key"
    r"|connection[-_]?string|[a-z0-9]+(?:_[a-z0-9]+)*_(?:key|secret|token|password)"
)
_REDACTIONS = (
    # key: value | key=value | 'key': 'value' | "key": "Bearer value" (quoted may contain spaces)
    (
        re.compile(
            rf"(?i)(?P<k>[\"']?\b(?:{_SECRET_KEYS})\b[\"']?\s*[:=]\s*)"
            r"(?:(?P<q>[\"'])(?:(?!(?P=q)).)*(?P=q)|(?:bearer\s+)?[^\s,;&}\]'\"]+)"
        ),
        r"\g<k>'[REDACTED]'",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{8,}=*"), "Bearer [REDACTED]"),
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
