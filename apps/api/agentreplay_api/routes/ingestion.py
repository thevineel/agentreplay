"""Versioned `/api/v1` telemetry ingestion and OTLP JSON routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_api.dependencies.auth import get_request_db_session, require_scopes
from agentreplay_api.dependencies.idempotency import (
    RedisIdempotencyManager,
    get_idempotency_manager,
)
from agentreplay_api.errors import ErrorResponse
from agentreplay_contracts.models import Trace as ContractTrace
from backend.security.api_keys import AuthContext
from backend.services.artifacts import ArtifactStore
from backend.services.ingestion import (
    BatchEventsRequest,
    BatchSpansRequest,
    BatchTracesIngestResponse,
    BatchTracesRequest,
    EventsIngestResponse,
    IngestionService,
    SpansIngestResponse,
    TraceIngestResponse,
)
from backend.services.otlp_translator import ExportTraceServiceRequest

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
    response_model=BatchTracesIngestResponse,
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
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Validate and persist a batch of traces compatible with Python SDK HTTPBatchExporter."""

    async def _execute() -> BatchTracesIngestResponse:
        return await service.ingest_trace_batch(
            session,
            auth=auth,
            traces=payload.traces,
        )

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
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Append v1.0 spans to existing traces owned by the authenticated project."""

    async def _execute() -> SpansIngestResponse:
        return await service.ingest_spans(session, auth=auth, spans=payload.spans)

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
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    """Append v1.0 events to existing spans owned by the authenticated project."""

    async def _execute() -> EventsIngestResponse:
        return await service.ingest_events(session, auth=auth, events=payload.events)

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
