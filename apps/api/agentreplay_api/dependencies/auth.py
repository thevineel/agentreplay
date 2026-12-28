"""FastAPI DB session, API-key authentication, and scope enforcement dependencies."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, cast

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.database.session import create_async_db_engine, create_session_maker
from backend.security.api_keys import AuthContext, authenticate_api_key


async def get_request_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an AsyncSession bound to the FastAPI app's asyncpg engine."""
    session_maker = cast(
        async_sessionmaker[AsyncSession] | None,
        getattr(request.app.state, "session_maker", None),
    )
    if session_maker is None:
        # Defensive fallback when invoked without lifespan initialization.
        engine = create_async_db_engine()
        session_maker = create_session_maker(engine)
        request.app.state.db_engine = engine
        request.app.state.session_maker = session_maker

    async with session_maker() as session:
        try:
            yield session
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            await session.close()


async def require_auth(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    session: AsyncSession = Depends(get_request_db_session),  # noqa: B008
) -> AuthContext:
    """Authenticate `Authorization: Bearer <api_key>` and return immutable AuthContext."""
    return await authenticate_api_key(session, authorization)


def require_scopes(*required_scopes: str) -> Callable[[AuthContext], Awaitable[AuthContext]]:
    """Build a FastAPI dependency enforcing that AuthContext includes all required scopes."""

    async def _checker(
        auth: Annotated[AuthContext, Depends(require_auth)],
    ) -> AuthContext:
        auth.require_scopes(*required_scopes)
        return auth

    return _checker
