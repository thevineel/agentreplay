"""FastAPI application entrypoint, lifespan management, health/readiness, and routing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentreplay_api.config import APISettings, get_api_settings
from agentreplay_api.errors import RequestIDMiddleware, register_exception_handlers
from agentreplay_api.routes.ingestion import router as ingestion_router
from agentreplay_api.routes.traces import router as traces_router
from backend.database.session import create_async_db_engine, create_session_maker
from backend.services.artifacts import ArtifactStore
from backend.services.job_queue import RedisJobQueueProducer


class HealthResponse(BaseModel):
    """Liveness probe response."""

    status: str
    service: str
    environment: str


class ReadinessChecks(BaseModel):
    """Backing dependency connectivity states."""

    postgres: str
    redis: str
    s3: str


class ReadinessResponse(BaseModel):
    """Readiness probe response."""

    status: str
    checks: ReadinessChecks


def create_app(settings: APISettings | None = None) -> FastAPI:
    """Create and configure the AgentReplay modular-monolith FastAPI application."""
    resolved_settings = settings or get_api_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        db_engine = create_async_db_engine()
        session_maker = create_session_maker(db_engine)
        redis_client: Redis = Redis.from_url(
            resolved_settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
        artifact_store = ArtifactStore()
        job_queue = RedisJobQueueProducer(redis_client)
        application.state.settings = resolved_settings
        application.state.db_engine = db_engine
        application.state.session_maker = session_maker
        application.state.redis = redis_client
        application.state.artifact_store = artifact_store
        application.state.job_queue = job_queue
        application.state.idempotency_ttl_seconds = resolved_settings.idempotency_ttl_seconds
        application.state.idempotency_lock_ttl_seconds = (
            resolved_settings.idempotency_lock_ttl_seconds
        )
        try:
            yield
        finally:
            await redis_client.aclose()
            await db_engine.dispose()

    app = FastAPI(
        title=resolved_settings.api_title,
        version=resolved_settings.api_version,
        description="Modular monolith API for AgentReplay trace ingestion, OTLP, and replay.",
        lifespan=lifespan,
    )

    app.add_middleware(RequestIDMiddleware)
    cors_origins = resolved_settings.parsed_cors_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    register_exception_handlers(app)
    app.include_router(ingestion_router)
    app.include_router(traces_router)

    @app.get(
        "/health",
        response_model=HealthResponse,
        tags=["system"],
        summary="Service liveness probe",
    )
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service="agentreplay-api",
            environment=resolved_settings.agentreplay_env,
        )

    @app.get(
        "/ready",
        response_model=ReadinessResponse,
        tags=["system"],
        summary="PostgreSQL, Redis, and MinIO/S3 readiness probe",
    )
    async def ready(request: Request) -> Response:
        pg_status = "error"
        redis_status = "error"
        s3_status = "error"

        db_engine = cast(AsyncEngine | None, getattr(request.app.state, "db_engine", None))
        if db_engine is not None:
            try:
                async with db_engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                pg_status = "ok"
            except SQLAlchemyError:
                pg_status = "error"

        redis_client = cast(Redis | None, getattr(request.app.state, "redis", None))
        if redis_client is not None:
            try:
                pong = await redis_client.ping()
                redis_status = "ok" if pong else "error"
            except RedisError:
                redis_status = "error"

        artifact_store = cast(
            ArtifactStore | None,
            getattr(request.app.state, "artifact_store", None),
        )
        if artifact_store is not None and await artifact_store.check_bucket_health():
            s3_status = "ok"

        all_ready = pg_status == "ok" and redis_status == "ok" and s3_status == "ok"
        payload = ReadinessResponse(
            status="ready" if all_ready else "degraded",
            checks=ReadinessChecks(postgres=pg_status, redis=redis_status, s3=s3_status),
        )
        return JSONResponse(
            status_code=(status.HTTP_200_OK if all_ready else status.HTTP_503_SERVICE_UNAVAILABLE),
            content=payload.model_dump(mode="json"),
        )

    return app


app = create_app()
