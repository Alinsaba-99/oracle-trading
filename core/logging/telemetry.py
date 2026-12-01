"""Opt-in OTLP export; the structured logging pipeline does not require the SDK."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def init_opentelemetry(service_name: str = "oracle") -> bool:
    """Enable tracing if an OTLP endpoint and the telemetry extra are configured."""
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not endpoint:
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("OpenTelemetry tracing requires the telemetry extra")
        return False

    try:
        resource = Resource(attributes={SERVICE_NAME: service_name})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        trace.set_tracer_provider(provider)
    except Exception as exc:
        logger.warning("OpenTelemetry init failed (%s)", type(exc).__name__)
        return False
    return True
