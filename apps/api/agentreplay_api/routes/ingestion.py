"""Versioned `/api/v1` telemetry ingestion and OTLP JSON routes."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_api.dependencies.auth import get_request_db_session, require_scopes
from agentreplay_api.dependencies.idempotency import (
    RedisIdempotencyManager,
    get_idempotency_manager,
)
from agentreplay_api.errors import AgentReplayAPIError, ErrorResponse
from agentreplay_contracts.models import Trace as ContractTrace
from backend.security.api_keys import AuthContext, require_auth_tenant_match
from backend.services.artifacts import ArtifactStore
from backend.services.ingestion import (
    AsyncBatchIngestResponse,
    BatchEventsRequest,
    BatchSpansRequest,
    BatchTracesIngestResponse,
    BatchTracesRequest,
    EventsIngestResponse,
    IngestionService,
    SpansIngestResponse,
    TraceIngestResponse,
)
from backend.services.job_queue import RedisJobQueueProducer
from backend.services.otlp_translator import ExportTraceServiceRequest

_logger = logging.getLogger("agentreplay.api")

router = APIRouter(prefix="/api/v1", tags=["ingestion"])

_WRITE_AUTH = Depends(require_scopes("traces:write"))

_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    403: {"model": ErrorResponse, "description": "Insufficient scope or tenant mismatch"},
    404: {"model": ErrorResponse, "description": "Parent trace or span not found"},
    409: {"model": ErrorResponse, "description": "Idempotency conflict or duplicate resource"},
    422: {"model": ErrorResponse, "description": "Schema or request validation error"},
}


def get_ingestion_service(request: Request) -> IngestionService:
    """Provide IngestionService wired with the app's ArtifactStore."""
    existing_store = getattr(request.app.state, "artifact_store", None)
    store = existing_store if isinstance(existing_store, ArtifactStore) else ArtifactStore()
    request.app.state.artifact_store = store
    return IngestionService(artifact_store=store)


def get_job_queue(request: Request) -> RedisJobQueueProducer | None:
    """Return app-scoped RedisJobQueueProducer if Redis is configured on app.state."""
    existing = getattr(request.app.state, "job_queue", None)
    if isinstance(existing, RedisJobQueueProducer):
        return existing
    redis_client = cast(Redis | None, getattr(request.app.state, "redis", None))
    if redis_client is None:
        return None
    producer = RedisJobQueueProducer(redis_client)
    request.app.state.job_queue = producer
    return producer


async def _publish_trace_rollups_nonfatal(
    job_queue: RedisJobQueueProducer | None,
    *,
    project_id: uuid.UUID,
    trace_ids: Iterable[uuid.UUID],
) -> None:
    """Best-effort enqueue of `trace_rollup` jobs after successful ingestion."""
    if job_queue is None:
        return
    for tid in dict.fromkeys(trace_ids):
        try:
            await job_queue.enqueue_trace_rollup(project_id=project_id, trace_id=tid)
        except Exception as exc:
            _logger.warning(
                "Non-fatal: failed enqueueing trace_rollup job for trace_id=%s: %s",
                tid,
                exc,
            )


@router.post(
    "/traces",
    response_model=TraceIngestResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_ERROR_RESPONSES,
    summary="Ingest a single v1.0 execution trace",
)
async def ingest_single_trace(
    request: Request,
    payload: ContractTrace,
    auth: Annotated[AuthContext, _WRITE_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    idempotency: Annotated[RedisIdempotencyManager, Depends(get_idempotency_manager)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Validate and persist a single schema-v1.0 trace bound to the authenticated project."""

    async def _execute() -> TraceIngestResponse:
        return await service.ingest_trace(session, auth=auth, trace=payload)

    return await idempotency.execute(
        request=request,
        auth=auth,
        idempotency_key=idempotency_key,
        status_code=status.HTTP_201_CREATED,
        handler=_execute,
    )


@router.post(
    "/traces/batch",
    response_model=BatchTracesIngestResponse | AsyncBatchIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ERROR_RESPONSES,
    summary="Ingest a batch of v1.0 execution traces",
)
async def ingest_traces_batch(
    request: Request,
    payload: BatchTracesRequest,
    auth: Annotated[AuthContext, _WRITE_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    idempotency: Annotated[RedisIdempotencyManager, Depends(get_idempotency_manager)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    job_queue: Annotated[RedisJobQueueProducer | None, Depends(get_job_queue)],
    mode: Annotated[Literal["sync", "async"], Query()] = "sync",
    async_flag: Annotated[bool, Query(alias="async")] = False,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Validate and persist a batch of traces synchronously or queue asynchronously."""
    run_async = mode == "async" or async_flag

    async def _execute() -> BatchTracesIngestResponse | AsyncBatchIngestResponse:
        if run_async:
            for trace in payload.traces:
                require_auth_tenant_match(auth, trace.project_id)
            if job_queue is None:
                raise AgentReplayAPIError(
                    status_code=503,
                    code="queue_unavailable",
                    message="Async ingestion queue is not available.",
                )
            serialized = [t.model_dump(mode="json") for t in payload.traces]
            envelope, _ = await job_queue.enqueue_batch_ingest(
                organization_id=auth.organization_id,
                project_id=auth.project_id,
                api_key_id=auth.api_key_id,
                scopes=tuple(sorted(auth.scopes)),
                traces_payload=serialized,
            )
            return AsyncBatchIngestResponse(
                job_id=envelope.job_id,
                stream=job_queue.stream_key,
                traces_queued=len(payload.traces),
            )

        resp = await service.ingest_trace_batch(
            session,
            auth=auth,
            traces=payload.traces,
        )
        await _publish_trace_rollups_nonfatal(
            job_queue,
            project_id=auth.project_id,
            trace_ids=[item.trace_id for item in resp.traces],
        )
        return resp

    return await idempotency.execute(
        request=request,
        auth=auth,
        idempotency_key=idempotency_key,
        status_code=status.HTTP_202_ACCEPTED,
        handler=_execute,
    )


@router.post(
    "/spans",
    response_model=SpansIngestResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_ERROR_RESPONSES,
    summary="Append spans to an existing project trace",
)
async def ingest_spans(
    request: Request,
    payload: BatchSpansRequest,
    auth: Annotated[AuthContext, _WRITE_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    idempotency: Annotated[RedisIdempotencyManager, Depends(get_idempotency_manager)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    job_queue: Annotated[RedisJobQueueProducer | None, Depends(get_job_queue)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Append v1.0 spans to existing traces owned by the authenticated project."""

    async def _execute() -> SpansIngestResponse:
        resp = await service.ingest_spans(session, auth=auth, spans=payload.spans)
        await _publish_trace_rollups_nonfatal(
            job_queue,
            project_id=auth.project_id,
            trace_ids=resp.trace_ids,
        )
        return resp

    return await idempotency.execute(
        request=request,
        auth=auth,
        idempotency_key=idempotency_key,
        status_code=status.HTTP_201_CREATED,
        handler=_execute,
    )


@router.post(
    "/events",
    response_model=EventsIngestResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_ERROR_RESPONSES,
    summary="Append events to an existing project span",
)
async def ingest_events(
    request: Request,
    payload: BatchEventsRequest,
    auth: Annotated[AuthContext, _WRITE_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    idempotency: Annotated[RedisIdempotencyManager, Depends(get_idempotency_manager)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    job_queue: Annotated[RedisJobQueueProducer | None, Depends(get_job_queue)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Append v1.0 events to existing spans owned by the authenticated project."""

    async def _execute() -> EventsIngestResponse:
        resp = await service.ingest_events(session, auth=auth, events=payload.events)
        await _publish_trace_rollups_nonfatal(
            job_queue,
            project_id=auth.project_id,
            trace_ids=resp.trace_ids,
        )
        return resp

    return await idempotency.execute(
        request=request,
        auth=auth,
        idempotency_key=idempotency_key,
        status_code=status.HTTP_201_CREATED,
        handler=_execute,
    )


@router.post(
    "/otlp/v1/traces",
    response_model=BatchTracesIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ERROR_RESPONSES,
    summary="Ingest OpenTelemetry OTLP JSON traces with OpenInference attributes",
)
async def ingest_otlp_traces(
    request: Request,
    payload: ExportTraceServiceRequest,
    auth: Annotated[AuthContext, _WRITE_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    idempotency: Annotated[RedisIdempotencyManager, Depends(get_idempotency_manager)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Translate OTLP/HTTP JSON ExportTraceServiceRequest into AgentReplay traces."""

    async def _execute() -> BatchTracesIngestResponse:
        return await service.ingest_otlp_traces(
            session,
            auth=auth,
            request=payload,
        )

    return await idempotency.execute(
        request=request,
        auth=auth,
        idempotency_key=idempotency_key,
        status_code=status.HTTP_202_ACCEPTED,
        handler=_execute,
    )
