"""Tests for logging infrastructure."""

import json
import logging
import sys
from collections.abc import Iterator

import pytest
import structlog

from core.logging import TraceContext, configure_logging, get_logger, setup_logging
from core.logging.telemetry import init_opentelemetry


@pytest.fixture(autouse=True)
def reset_structlog() -> Iterator[None]:
    """Restore the logging state (including pytest capture) after each test."""
    config = structlog.get_config()
    was_configured = structlog.is_configured()
    handlers = logging.root.handlers.copy()
    level = logging.root.level
    structlog.reset_defaults()
    try:
        yield
    finally:
        logging.root.handlers[:] = handlers
        logging.root.setLevel(level)
        logging.captureWarnings(False)
        if was_configured:
            structlog.configure(**config)
        else:
            structlog.reset_defaults()


class TestConfigureLogging:
    def test_dev_mode_console(self):
        configure_logging(environment="development")
        log = get_logger("test")
        # Should not raise
        log.info("hello dev")

    def test_production_mode_json(self, capsys):
        configure_logging(environment="production")
        log = get_logger("test_json")
        log.info("hello prod", extra_field=42)

        out = capsys.readouterr().err
        parsed = json.loads(out.strip())
        assert parsed["event"] == "hello prod"
        assert parsed["extra_field"] == 42
        assert "logger" in parsed
        assert "timestamp" in parsed

    def test_log_level_filtering(self, capsys):
        configure_logging(environment="production", log_level="WARNING")
        log = get_logger("filter_test")
        log.info("should be silent")
        log.warning("should appear")

        out = capsys.readouterr().err
        assert "should be silent" not in out
        assert "should appear" in out

    def test_stdlib_bridging(self, capsys):
        """stdlib logging through structlog."""
        configure_logging(environment="production")
        stdlib_logger = logging.getLogger("stdlib_test")
        stdlib_logger.warning("from stdlib")

        out = capsys.readouterr().err
        parsed = json.loads(out.strip())
        assert parsed["event"] == "from stdlib"
        assert parsed["logger"] == "stdlib_test"

    def test_trace_context_on_structlog_and_stdlib(self, capsys):
        setup_logging()
        with (
            TraceContext("decision-123") as context,
            structlog.contextvars.bound_contextvars(request_id="request-123"),
        ):
            get_logger("native").info("from structlog")
            logging.getLogger("bridged").warning("from stdlib")
        get_logger("native").info("after trace")

        native, bridged, after = map(json.loads, capsys.readouterr().err.splitlines())
        for entry in (native, bridged):
            assert entry["trace_id"] == "decision-123"
            assert entry["span_id"] == context.span_id
            assert entry["request_id"] == "request-123"
        assert "trace_id" not in after
        assert "span_id" not in after

    def test_bound_context(self, capsys):
        configure_logging(environment="production")
        log = get_logger("ctx_test").bind(user_id=42)
        log.info("bound context")

        out = capsys.readouterr().err
        parsed = json.loads(out.strip())
        assert parsed["user_id"] == 42


def test_missing_telemetry_extra_does_not_break_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "opentelemetry", None)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert init_opentelemetry() is False

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel.invalid")
    assert init_opentelemetry() is False
