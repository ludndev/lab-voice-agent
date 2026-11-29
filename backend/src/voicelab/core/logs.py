"""Structured JSON logging (structlog) to stdout, with secret and transcript redaction."""

from __future__ import annotations

import logging
import re
import sys
from typing import IO, Any

import structlog
from structlog.contextvars import bind_contextvars, merge_contextvars
from structlog.types import EventDict, Processor, WrappedLogger

REDACTED = "[REDACTED]"

# Keys whose value is never logged (matched on whole `_`-separated words).
_SENSITIVE_KEY = re.compile(
    r"(^|_)(authorization|cookie|token|apikey|api_key|secret|password|passwd|transcript|text)($|_)"
)
# Secrets that slip into free text: bearer tokens, Slack tokens, credentials in URLs.
_SECRET_VALUE = re.compile(
    r"(Bearer\s+\S+|xox[a-z]-[\w-]+|xapp-[\w-]+|(?<=://)[^\s/@]+:[^\s/@]+(?=@))", re.IGNORECASE
)

_HANDLER_MARK = "_voicelab_json_handler"
# httpx logs full request URLs at INFO.
_NOISY_LOGGERS = ("httpx", "httpcore")


def _redact(value: Any, key: str | None = None) -> Any:
    if key is not None and _SENSITIVE_KEY.search(key.lower().replace("-", "_")):
        return REDACTED
    if isinstance(value, dict):
        return {k: _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(REDACTED, value)
    return value


def redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    return {k: _redact(v, k) for k, v in event_dict.items()}


def bind_call_id(call_id: str) -> None:
    """Add `call_id` to every log line of the current request/task (contextvars)."""
    bind_contextvars(call_id=call_id)


def configure_logging(app_env: str = "dev", stream: IO[str] | None = None) -> None:
    """JSON logs on stdout. Idempotent: replaces only the handler installed by a previous call."""
    shared: list[Processor] = [
        merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            redact_processor,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)
    setattr(handler, _HANDLER_MARK, True)

    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("voicelab").setLevel(logging.DEBUG if app_env == "dev" else logging.INFO)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
