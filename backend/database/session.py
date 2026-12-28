"""Async SQLAlchemy engine factory, sessionmaker, and FastAPI session dependency."""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.database.config import DatabaseSettings, get_database_settings


def create_async_db_engine(settings: DatabaseSettings | None = None) -> AsyncEngine:
    """Create a configured asyncpg SQLAlchemy engine."""
    resolved = settings or get_database_settings()
    return create_async_engine(
        resolved.database_url,
        echo=resolved.echo,
        pool_size=resolved.pool_size,
        max_overflow=resolved.max_overflow,
        pool_timeout=resolved.pool_timeout_s,
        pool_pre_ping=True,
    )


def create_session_maker(
    engine: AsyncEngine | None = None,
) -> async_sessionmaker[AsyncSession]:
    """Build an async_sessionmaker bound to the supplied or default engine."""
    target_engine = engine or get_default_engine()
    return async_sessionmaker(
        bind=target_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@lru_cache(maxsize=1)
def get_default_engine() -> AsyncEngine:
    """Return process-wide cached AsyncEngine."""
    return create_async_db_engine()


@lru_cache(maxsize=1)
def get_default_session_maker() -> async_sessionmaker[AsyncSession]:
    """Return process-wide cached async_sessionmaker."""
    return create_session_maker(get_default_engine())


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an AsyncSession with automatic rollback on errors."""
    session_factory = get_default_session_maker()
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
