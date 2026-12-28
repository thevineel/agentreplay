"""Versioned `/api/v1/traces` cursor-paginated read and artifact download endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_api.dependencies.auth import get_request_db_session, require_scopes
from agentreplay_api.errors import ErrorResponse
from agentreplay_contracts.models import ExecutionStatus, SpanKind
from backend.database.models import Artifact, Event, Span
from backend.repositories.traces import (
    TraceListFilters,
    TraceRepository,
    TraceSummaryRecord,
)
from backend.security.api_keys import AuthContext
from backend.services.artifacts import ArtifactStore

router = APIRouter(prefix="/api/v1/traces", tags=["traces"])

_READ_AUTH = Depends(require_scopes("traces:read"))

_READ_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    403: {"model": ErrorResponse, "description": "Insufficient scope"},
    404: {"model": ErrorResponse, "description": "Trace or artifact not found"},
    422: {"model": ErrorResponse, "description": "Invalid query parameter or cursor"},
    502: {"model": ErrorResponse, "description": "Artifact integrity verification failed"},
}


class TraceSummaryItem(BaseModel):
    """Single trace entry returned in cursor-paginated list and detail endpoints."""

    trace_id: uuid.UUID
    project_id: uuid.UUID
    session_id: uuid.UUID | None
    status: ExecutionStatus
    started_at: datetime
    ended_at: datetime | None
    duration_ms: float | None
    root_span_id: uuid.UUID
    span_count: int
    error_count: int
    total_tokens: int
    estimated_cost_usd: float | None
    resource_attributes: dict[str, object]
    redaction_summary: dict[str, object]
    created_at: datetime

    @classmethod
    def from_record(cls, record: TraceSummaryRecord) -> TraceSummaryItem:
        """Build response model from repository TraceSummaryRecord."""
        t = record.trace
        return cls(
            trace_id=t.id,
            project_id=t.project_id,
            session_id=t.session_id,
            status=t.status,
            started_at=t.started_at,
            ended_at=t.ended_at,
            duration_ms=record.duration_ms,
            root_span_id=t.root_span_id,
            span_count=record.span_count,
            error_count=record.error_count,
            total_tokens=t.total_tokens,
            estimated_cost_usd=t.estimated_cost_usd,
            resource_attributes=t.resource_attributes,
            redaction_summary=t.redaction_summary,
            created_at=t.created_at,
        )


class TraceListResponse(BaseModel):
    """Cursor-paginated trace list response."""

    items: list[TraceSummaryItem]
    next_cursor: str | None
    has_more: bool


class SpanRecordItem(BaseModel):
    """Serialized span record returned by GET /api/v1/traces/{trace_id}/spans."""

    span_id: uuid.UUID
    trace_id: uuid.UUID
    parent_span_id: uuid.UUID | None
    kind: SpanKind
    name: str
    status: ExecutionStatus
    provider: str | None
    model: str | None
    started_at: datetime
    ended_at: datetime | None
    duration_ms: float | None
    attributes: dict[str, object]
    input: object | None
    output: object | None
    usage: dict[str, object] | None
    error: dict[str, object] | None
    replay_provenance: dict[str, object]

    @classmethod
    def from_orm_model(cls, span: Span) -> SpanRecordItem:
        """Convert SQLAlchemy Span row to API response model."""
        return cls(
            span_id=span.id,
            trace_id=span.trace_id,
            parent_span_id=span.parent_span_id,
            kind=span.kind,
            name=span.name,
            status=span.status,
            provider=span.provider,
            model=span.model,
            started_at=span.started_at,
            ended_at=span.ended_at,
            duration_ms=span.duration_ms,
            attributes=span.attributes,
            input=span.input_payload,
            output=span.output_payload,
            usage=span.usage,
            error=span.error,
            replay_provenance=span.replay_provenance,
        )


class TraceSpansResponse(BaseModel):
    """Ordered spans belonging to a trace."""

    trace_id: uuid.UUID
    items: list[SpanRecordItem]


class EventRecordItem(BaseModel):
    """Serialized execution event returned by GET /api/v1/traces/{trace_id}/events."""

    event_id: uuid.UUID
    span_id: uuid.UUID
    event_type: str
    timestamp: datetime
    payload: object | None
    attributes: dict[str, object]

    @classmethod
    def from_orm_model(cls, event: Event) -> EventRecordItem:
        """Convert SQLAlchemy Event row to API response model."""
        return cls(
            event_id=event.id,
            span_id=event.span_id,
            event_type=event.event_type,
            timestamp=event.timestamp,
            payload=event.payload,
            attributes=event.attributes,
        )


class TraceEventsResponse(BaseModel):
    """Ordered execution events belonging to a trace."""

    trace_id: uuid.UUID
    items: list[EventRecordItem]


class ArtifactMetadataItem(BaseModel):
    """Artifact metadata entry returned by GET /api/v1/traces/{trace_id}/artifacts."""

    artifact_id: uuid.UUID
    span_id: uuid.UUID
    object_key: str
    content_type: str
    sha256_checksum: str
    size_bytes: int
    redacted: bool
    created_at: datetime

    @classmethod
    def from_orm_model(cls, artifact: Artifact) -> ArtifactMetadataItem:
        """Convert SQLAlchemy Artifact row to API response model."""
        return cls(
            artifact_id=artifact.id,
            span_id=artifact.span_id,
            object_key=artifact.object_key,
            content_type=artifact.content_type,
            sha256_checksum=artifact.sha256_checksum,
            size_bytes=artifact.size_bytes,
            redacted=artifact.redacted,
            created_at=artifact.created_at,
        )


class TraceArtifactsResponse(BaseModel):
    """Artifact metadata list for a trace."""

    trace_id: uuid.UUID
    items: list[ArtifactMetadataItem]


def get_trace_repository() -> TraceRepository:
    """Provide TraceRepository instance."""
    return TraceRepository()


def get_artifact_store(request: Request) -> ArtifactStore:
    """Return app-scoped ArtifactStore (or create fallback if invoked without lifespan)."""
    existing = getattr(request.app.state, "artifact_store", None)
    if isinstance(existing, ArtifactStore):
        return existing
    store = ArtifactStore()
    request.app.state.artifact_store = store
    return store


@router.get(
    "",
    response_model=TraceListResponse,
    responses=_READ_ERROR_RESPONSES,
    summary="List tenant traces with keyset cursor pagination",
)
async def list_traces(
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query()] = None,
    status: Annotated[ExecutionStatus | None, Query()] = None,
    session_id: Annotated[uuid.UUID | None, Query()] = None,
    model: Annotated[str | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
    started_after: Annotated[datetime | None, Query()] = None,
    started_before: Annotated[datetime | None, Query()] = None,
    min_duration_ms: Annotated[float | None, Query(ge=0.0)] = None,
) -> TraceListResponse:
    """Return cursor-paginated traces ordered by `(started_at DESC, trace_id DESC)`."""
    filters = TraceListFilters(
        status=status,
        session_id=session_id,
        model=model,
        search=search,
        started_after=started_after,
        started_before=started_before,
        min_duration_ms=min_duration_ms,
    )
    page = await repo.list_traces(
        session,
        project_id=auth.project_id,
        limit=limit,
        cursor=cursor,
        filters=filters,
    )
    return TraceListResponse(
        items=[TraceSummaryItem.from_record(rec) for rec in page.items],
        next_cursor=page.next_cursor,
        has_more=page.has_more,
    )


@router.get(
    "/{trace_id}",
    response_model=TraceSummaryItem,
    responses=_READ_ERROR_RESPONSES,
    summary="Get trace detail and summary statistics",
)
async def get_trace_detail(
    trace_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
) -> TraceSummaryItem:
    """Fetch detailed trace summary scoped to `auth.project_id`."""
    record = await repo.get_trace_summary(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    return TraceSummaryItem.from_record(record)


@router.get(
    "/{trace_id}/spans",
    response_model=TraceSpansResponse,
    responses=_READ_ERROR_RESPONSES,
    summary="List ordered spans for a trace",
)
async def list_trace_spans(
    trace_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
) -> TraceSpansResponse:
    """Fetch complete span hierarchy ordered by `(started_at ASC, id ASC)`."""
    spans = await repo.list_trace_spans(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    return TraceSpansResponse(
        trace_id=trace_id,
        items=[SpanRecordItem.from_orm_model(span) for span in spans],
    )


@router.get(
    "/{trace_id}/events",
    response_model=TraceEventsResponse,
    responses=_READ_ERROR_RESPONSES,
    summary="List ordered execution events for a trace",
)
async def list_trace_events(
    trace_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
) -> TraceEventsResponse:
    """Fetch all execution events across the trace's spans ordered by `timestamp ASC`."""
    events = await repo.list_trace_events(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    return TraceEventsResponse(
        trace_id=trace_id,
        items=[EventRecordItem.from_orm_model(evt) for evt in events],
    )


@router.get(
    "/{trace_id}/artifacts",
    response_model=TraceArtifactsResponse,
    responses=_READ_ERROR_RESPONSES,
    summary="List offloaded artifact metadata for a trace",
)
async def list_trace_artifacts(
    trace_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
) -> TraceArtifactsResponse:
    """List artifact metadata references scoped strictly to `auth.project_id` and `trace_id`."""
    artifacts = await repo.list_trace_artifacts(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    return TraceArtifactsResponse(
        trace_id=trace_id,
        items=[ArtifactMetadataItem.from_orm_model(art) for art in artifacts],
    )


@router.get(
    "/{trace_id}/artifacts/{artifact_id}",
    responses=_READ_ERROR_RESPONSES,
    summary="Download and verify checksum of an offloaded artifact",
)
async def download_trace_artifact(
    trace_id: uuid.UUID,
    artifact_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
    store: Annotated[ArtifactStore, Depends(get_artifact_store)],
) -> Response:
    """Download artifact bytes from MinIO/S3 and verify SHA-256 integrity."""
    artifact = await repo.get_trace_artifact(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
        artifact_id=artifact_id,
    )
    raw_bytes = await store.get_artifact_bytes(
        object_key=artifact.object_key,
        expected_sha256=artifact.sha256_checksum,
    )
    return Response(
        content=raw_bytes,
        media_type=artifact.content_type,
        headers={
            "ETag": f'"{artifact.sha256_checksum}"',
            "X-Artifact-SHA256": artifact.sha256_checksum,
        },
    )
