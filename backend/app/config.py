"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.secrets import get_secret


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "meal-planner-agent"
    env: Literal["local", "staging", "prod"] = "local"
    port: int = 8080

    # Model Routing & Vertex AI configuration (global endpoint supports both Gemini 2.5 Flash & Gemini 4 Neon)
    gemini_model: str = "gemini-4-neon"
    gemini_fast_model: str = "gemini-2.5-flash"
    gemini_planning_model: str = "gemini-4-neon"
    google_genai_use_vertexai: bool = True
    google_cloud_project: str = "your-gcp-project-id"
    google_cloud_location: str = "global"
    google_api_key: str | None = None

    # Storage backend: "local" uses a JSON file for zero-setup dev; "firestore" uses GCP Firestore
    storage_backend: Literal["local", "firestore"] = "local"
    local_data_path: str = ".local_data/store.json"
    gcs_media_bucket: str | None = None

    # Vertex AI Memory Bank (Agent Engine ID when running in Vertex AI)
    memory_bank_agent_engine_id: str | None = None

    # Observability & Safety
    enable_otel_cloud_trace: bool = False
    enable_cloud_dlp: bool = False
    auto_save_confidence_threshold: float = 0.80
    max_tool_calls_per_turn: int = 6

    # Secret Manager integration
    use_secret_manager: bool = False
    gemini_api_key_secret_id: str = "meal-planner-gemini-api-key"

    # Default single-user ID for local dev (replaced by Firebase JWT uid in staging/prod)
    default_user_id: str = "local-dev-user"

    def resolve_api_key(self) -> str | None:
        """Resolve API key via Google Cloud Secret Manager when enabled, else env."""
        if self.use_secret_manager:
            secret_val = get_secret(self.gemini_api_key_secret_id, project_id=self.google_cloud_project)
            if secret_val:
                return secret_val
        return self.google_api_key


@lru_cache
def get_settings() -> Settings:
    return Settings()
