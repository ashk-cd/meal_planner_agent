"""Pillar 5: Dedicated Google Cloud Secret Manager loader with local-dev fallback."""

from __future__ import annotations

import logging
import os
from functools import lru_cache

logger = logging.getLogger("meal_agent.secrets")


@lru_cache(maxsize=32)
def get_secret(secret_id: str, project_id: str | None = None, version: str = "latest") -> str | None:
    """Fetch a secret from Google Cloud Secret Manager, falling back to environment variables locally.

    In staging/prod on Cloud Run, secrets are mounted via Secret Manager `secret_key_ref` or
    fetched dynamically via `SecretManagerServiceClient.access_secret_version`.
    """
    env_val = os.getenv(secret_id.upper().replace("-", "_"))
    if env_val:
        return env_val

    if not project_id or project_id == "your-gcp-project-id":
        return None

    try:
        from google.cloud import secretmanager  # type: ignore[import-untyped]

        client = secretmanager.SecretManagerServiceClient()
        name = f"projects/{project_id}/secrets/{secret_id}/versions/{version}"
        response = client.access_secret_version(request={"name": name})
        return response.payload.data.decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Secret Manager lookup skipped/failed for %s: %s", secret_id, exc)
        return None
