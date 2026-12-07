"""Pillar 4: Active PII Redaction (Google Cloud DLP + deterministic regex fallback).

Redacts emails, phone numbers, credit cards, NRIC/SSN identifiers, and bearer/API keys
from logs, OpenTelemetry span attributes, and long-term memory consolidation payloads.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Any

from app.config import get_settings

logger = logging.getLogger("meal_agent.pii")

_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("CREDIT_CARD", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("SG_NRIC", re.compile(r"\b[STFG]\d{7}[A-Z]\b", re.IGNORECASE)),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)?\d{4}[\s.-]?\d{4}(?!\w)")),
    ("API_KEY", re.compile(r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{30,})\b")),
]

_SENSITIVE_KEYS = frozenset(
    {"email", "phone", "phone_number", "address", "home_address", "token", "api_key", "password", "authorization"}
)


class PIIRedactor:
    """Active PII redactor supporting Google Cloud DLP (Sensitive Data Protection) with regex fallback."""

    def __init__(self, project_id: str | None = None, enable_cloud_dlp: bool = False) -> None:
        self._project_id = project_id
        self._enable_cloud_dlp = enable_cloud_dlp
        self._dlp_client: Any = None
        if enable_cloud_dlp and project_id:
            try:
                from google.cloud import dlp_v2  # type: ignore[import-untyped]

                self._dlp_client = dlp_v2.DlpServiceClient()
            except Exception as exc:  # noqa: BLE001  # pragma: no cover
                logger.warning("Google Cloud DLP unavailable; falling back to local regex redactor: %s", exc)

    def redact_text(self, text: str) -> str:
        """Redact PII from a text string via Cloud DLP (when enabled) and deterministic regex patterns."""
        if not text:
            return text

        redacted = text
        if self._dlp_client is not None and self._project_id:
            try:  # pragma: no cover - requires live GCP DLP API
                parent = f"projects/{self._project_id}/locations/global"
                inspect_config = {
                    "info_types": [
                        {"name": "EMAIL_ADDRESS"},
                        {"name": "PHONE_NUMBER"},
                        {"name": "CREDIT_CARD_NUMBER"},
                        {"name": "PERSON_NAME"},
                        {"name": "STREET_ADDRESS"},
                        {"name": "SINGAPORE_NATIONAL_REGISTRATION_IDENTITY_CARD_NUMBER"},
                    ]
                }
                deidentify_config = {
                    "info_type_transformations": {
                        "transformations": [
                            {"primitive_transformation": {"replace_with_info_type_config": {}}}
                        ]
                    }
                }
                response = self._dlp_client.deidentify_content(
                    request={
                        "parent": parent,
                        "inspect_config": inspect_config,
                        "deidentify_config": deidentify_config,
                        "item": {"value": redacted},
                    }
                )
                redacted = response.item.value
            except Exception as exc:  # noqa: BLE001
                logger.warning("Cloud DLP call failed; applying local regex redaction: %s", exc)

        for label, pattern in _PII_PATTERNS:
            redacted = pattern.sub(f"[REDACTED_{label}]", redacted)
        return redacted

    def redact_value(self, value: Any, key_name: str = "") -> Any:
        """Recursively redact PII across dicts, lists, and strings."""
        if key_name.lower() in _SENSITIVE_KEYS and isinstance(value, str) and value:
            return f"[REDACTED_{key_name.upper()}]"
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {str(k): self.redact_value(v, key_name=str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        return value


@lru_cache
def get_pii_redactor() -> PIIRedactor:
    settings = get_settings()
    return PIIRedactor(
        project_id=settings.google_cloud_project,
        enable_cloud_dlp=settings.enable_cloud_dlp,
    )


def redact_pii(value: Any) -> Any:
    """Convenience helper to redact PII from any text or structured payload."""
    return get_pii_redactor().redact_value(value)
