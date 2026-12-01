"""Structured logging with stdlib bridging and task-local trace context."""

from __future__ import annotations

import contextvars
import logging
import sys
import uuid
from collections.abc import MutableMapping
from typing import Any

import structlog

_trace_id = contextvars.ContextVar("trace_id", default="")
_span_id = contextvars.ContextVar("span_id", default="")


def generate_trace_id() -> str:
    """Generate a UUID4 trace identifier."""
    return str(uuid.uuid4())


def generate_span_id() -> str:
    """Generate a new span identifier."""
    return uuid.uuid4().hex[:8]


def get_trace_id() -> str:
    return _trace_id.get()


def set_trace_id(trace_id: str | None = None) -> str:
    trace_id = trace_id or generate_trace_id()
    _trace_id.set(trace_id)
    return trace_id


def get_span_id() -> str:
    return _span_id.get()


def set_span_id(span_id: str | None = None) -> str:
    span_id = span_id or generate_span_id()
    _span_id.set(span_id)
    return span_id


class TraceContext:
    """Attach trace/span IDs to logs in this context, then restore the parent."""

    def __init__(self, trace_id: str | None = None) -> None:
        self.trace_id = trace_id or generate_trace_id()
        self.span_id = generate_span_id()
        self._parent_trace = ""
        self._parent_span = ""

    def __enter__(self) -> TraceContext:
        self._parent_trace = get_trace_id()
        self._parent_span = get_span_id()
        _trace_id.set(self.trace_id)
        _span_id.set(self.span_id)
        return self

    def __exit__(self, *_exc_info: Any) -> None:
        _trace_id.set(self._parent_trace)
        _span_id.set(self._parent_span)


def _add_trace_context(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    if trace_id := get_trace_id():
        event_dict["trace_id"] = trace_id
    if span_id := get_span_id():
        event_dict["span_id"] = span_id
    return event_dict


def configure_logging(
    environment: str = "development",
    log_level: str = "INFO",
    json_output: bool | None = None,
    _service_name: str = "oracle",
) -> None:
    """Configure structlog with stdlib bridging and optional JSON output.

    In production mode (environment="production"), automatically outputs JSON.
    In development, outputs pretty console by default.
    """
    timestamper = structlog.processors.TimeStamper(fmt="iso")

    if json_output is None:
        json_output = environment == "production"

    renderer = (
        structlog.dev.ConsoleRenderer() if not json_output else structlog.processors.JSONRenderer()
    )

    # Shared pre-processors applied before formatting (for both structlog and stdlib)
    pre_chain: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        _add_trace_context,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        timestamper,
    ]

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *pre_chain,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            # Use wrap_for_formatter so ProcessorFormatter handles final rendering
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # ProcessorFormatter handles both structlog-native and stdlib log records
    level = getattr(logging, log_level.upper(), logging.INFO)
    formatter = structlog.stdlib.ProcessorFormatter(processor=renderer, foreign_pre_chain=pre_chain)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)
    handler.setLevel(level)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level)
    logging.captureWarnings(True)


def setup_logging(level: str = "INFO") -> None:
    """Use the legacy level-based output convention with the shared pipeline."""
    configure_logging(log_level=level, json_output=level.upper() != "DEBUG")
