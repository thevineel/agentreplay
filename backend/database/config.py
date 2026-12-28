"""Async PostgreSQL database settings loaded from environment / .env."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_LOCAL_DATABASE_URL = (
    "postgresql+asyncpg://agentreplay:agentreplay_local_dev@localhost:5432/agentreplay"
)


class DatabaseSettings(BaseSettings):
    """Configuration for SQLAlchemy async engine and Alembic migrations."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(default=DEFAULT_LOCAL_DATABASE_URL, alias="DATABASE_URL")
    pool_size: int = Field(default=10, ge=1, alias="DATABASE_POOL_SIZE")
    max_overflow: int = Field(default=20, ge=0, alias="DATABASE_MAX_OVERFLOW")
    pool_timeout_s: float = Field(default=30.0, gt=0.0, alias="DATABASE_POOL_TIMEOUT_S")
    echo: bool = Field(default=False, alias="DATABASE_ECHO")

    @field_validator("database_url")
    @classmethod
    def _ensure_asyncpg_driver(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned.startswith("postgres://"):
            return "postgresql+asyncpg://" + cleaned.removeprefix("postgres://")
        if cleaned.startswith("postgresql://"):
            return "postgresql+asyncpg://" + cleaned.removeprefix("postgresql://")
        return cleaned


@lru_cache(maxsize=1)
def get_database_settings() -> DatabaseSettings:
    """Return cached DatabaseSettings instance."""
    return DatabaseSettings()
