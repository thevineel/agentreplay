"""FastAPI application settings loaded from environment / .env."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class APISettings(BaseSettings):
    """Configuration for the AgentReplay FastAPI ingestion and replay API."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    agentreplay_env: str = Field(default="local", alias="AGENTREPLAY_ENV")
    api_title: str = Field(default="AgentReplay API", alias="AGENTREPLAY_API_TITLE")
    api_version: str = Field(default="0.1.0", alias="AGENTREPLAY_API_VERSION")
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    idempotency_ttl_seconds: int = Field(
        default=86_400,
        ge=60,
        alias="IDEMPOTENCY_TTL_SECONDS",
    )
    idempotency_lock_ttl_seconds: int = Field(
        default=30,
        ge=5,
        alias="IDEMPOTENCY_LOCK_TTL_SECONDS",
    )


@lru_cache(maxsize=1)
def get_api_settings() -> APISettings:
    """Return cached APISettings instance."""
    return APISettings()
