"""Pillar 4: OpenTelemetry tracing, Intent vs. Outcome logging, and PII-redacted JSON audit logs."""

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
from app.pii import redact_pii


class _JsonLogFormatter(logging.Formatter):
    """Formats logs as Cloud Logging compatible JSON with OpenTelemetry trace correlation and active PII redaction."""

    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        payload: dict[str, Any] = {
            "severity": record.levelname,
            "message": redact_pii(record.getMessage()),
            "logger": record.name,
        }
        if ctx and ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")
        if hasattr(record, "audit_fields") and isinstance(record.audit_fields, dict):
            payload.update(redact_pii(record.audit_fields))
        return json.dumps(payload, default=str)


def hash_user_id(user_id: str) -> str:
    """Salted-style short hash so raw user_ids never appear in trace attributes."""
    return hashlib.sha256(f"meal-agent:{user_id}".encode()).hexdigest()[:12]


def setup_telemetry() -> trace.Tracer:
    """Configure OpenTelemetry tracer and PII-redacted JSON logger (Cloud Trace when enabled)."""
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
    """Emit a structured, PII-redacted mutation/undo audit event for Cloud Monitoring & KPIs."""
    logger = logging.getLogger("meal_agent.audit")
    logger.info(
        action,
        extra={
            "audit_fields": {
                "event_type": "audit",
                "action": action,
                "user_hash": hash_user_id(user_id),
                **redact_pii(fields),
            }
        },
    )


def log_tool_intent(
    action_id: str,
    tool_name: str,
    user_id: str,
    intended_args: dict[str, Any],
    turn_tool_call_index: int,
) -> None:
    """Log explicit pre-execution agent INTENT before a tool mutates or reads state."""
    logger = logging.getLogger("meal_agent.intent_outcome")
    redacted_args = redact_pii(intended_args)
    span = trace.get_current_span()
    if span:
        span.add_event(
            "tool.intent",
            {
                "action_id": action_id,
                "tool.name": tool_name,
                "tool.call_index": turn_tool_call_index,
                "tool.intended_args": json.dumps(redacted_args, default=str)[:512],
            },
        )
    logger.info(
        f"INTENT execute {tool_name}",
        extra={
            "audit_fields": {
                "event_type": "tool_intent",
                "phase": "pre_execution",
                "action_id": action_id,
                "tool_name": tool_name,
                "turn_tool_call_index": turn_tool_call_index,
                "user_hash": hash_user_id(user_id),
                "intended_args": redacted_args,
            }
        },
    )


def log_tool_outcome(
    action_id: str,
    tool_name: str,
    user_id: str,
    status: str,
    latency_ms: float,
    card_type: str | None = None,
    error_hint: str | None = None,
) -> None:
    """Log explicit post-execution OUTCOME correlated 1-to-1 with its pre-execution INTENT."""
    logger = logging.getLogger("meal_agent.intent_outcome")
    redacted_hint = redact_pii(error_hint) if error_hint else None
    span = trace.get_current_span()
    if span:
        span.add_event(
            "tool.outcome",
            {
                "action_id": action_id,
                "tool.name": tool_name,
                "tool.status": status,
                "tool.latency_ms": round(latency_ms, 2),
                "tool.card_type": card_type or "",
            },
        )
    logger.info(
        f"OUTCOME {tool_name} -> {status}",
        extra={
            "audit_fields": {
                "event_type": "tool_outcome",
                "phase": "post_execution",
                "action_id": action_id,
                "tool_name": tool_name,
                "status": status,
                "latency_ms": round(latency_ms, 2),
                "card_type": card_type,
                "error_hint": redacted_hint,
                "user_hash": hash_user_id(user_id),
            }
        },
    )
