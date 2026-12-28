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
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        alias="CORS_ORIGINS",
    )

    def parsed_cors_origins(self) -> list[str]:
        """Parse comma-separated CORS_ORIGINS into non-empty origin strings."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_api_settings() -> APISettings:
    """Return cached APISettings instance."""
    return APISettings()
