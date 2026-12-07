"""Pillar 4: OpenTelemetry tracing and trace-correlated structured JSON audit logging."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from app.config import get_settings


class _JsonLogFormatter(logging.Formatter):
    """Formats logs as Cloud Logging compatible JSON with OpenTelemetry trace correlation."""

    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        payload: dict[str, Any] = {
            "severity": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        if ctx and ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")
        if hasattr(record, "audit_fields") and isinstance(record.audit_fields, dict):
            payload.update(record.audit_fields)
        return json.dumps(payload, default=str)


def hash_user_id(user_id: str) -> str:
    """Salted-style short hash so raw user_ids never appear in trace attributes."""
    return hashlib.sha256(f"meal-agent:{user_id}".encode()).hexdigest()[:12]


def setup_telemetry() -> trace.Tracer:
    """Configure OpenTelemetry tracer and JSON logger (Cloud Trace when enabled)."""
    settings = get_settings()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonLogFormatter())
    root_logger = logging.getLogger("meal_agent")
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)
    root_logger.propagate = False

    resource = Resource.create(
        {
            "service.name": settings.app_name,
            "deployment.environment": settings.env,
        }
    )
    provider = TracerProvider(resource=resource)

    if settings.enable_otel_cloud_trace:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - optional in local dev
            root_logger.warning("CloudTraceSpanExporter unavailable; falling back: %s", exc)
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)
    return trace.get_tracer(settings.app_name)


def log_audit_event(action: str, user_id: str, **fields: Any) -> None:
    """Emit a structured mutation/undo audit event for Cloud Monitoring & auto-save KPIs."""
    logger = logging.getLogger("meal_agent.audit")
    logger.info(
        action,
        extra={
            "audit_fields": {
                "event_type": "audit",
                "action": action,
                "user_hash": hash_user_id(user_id),
                **fields,
            }
        },
    )
