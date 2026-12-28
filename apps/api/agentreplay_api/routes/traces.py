"""Versioned `/api/v1/traces` cursor-paginated read and artifact download endpoints."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_api.dependencies.auth import get_request_db_session, require_scopes
from agentreplay_api.errors import AgentReplayAPIError, ErrorResponse
from agentreplay_contracts.models import (
    DependencySource,
    ErrorDetail,
    ExecutionStatus,
    RedactionSummary,
    ReplayProvenance,
    SpanKind,
    TokenUsage,
)
from agentreplay_contracts.models import Event as ContractEvent
from agentreplay_contracts.models import Span as ContractSpan
from agentreplay_contracts.models import Trace as ContractTrace
from agentreplay_replay import ReplayBundleExporter
from backend.database.models import Artifact, Event, Span
from backend.repositories.traces import (
    SummaryWindow,
    TraceListFilters,
    TraceOverviewSummary,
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


class TraceErrorPreviewItem(BaseModel):
    """Compact error type and message preview for failed traces."""

    type: str
    message: str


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
    root_name: str | None = None
    models: list[str] = Field(default_factory=list)
    error_preview: TraceErrorPreviewItem | None = None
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
            root_name=record.root_name,
            models=list(record.models),
            error_preview=(
                TraceErrorPreviewItem(
                    type=record.error_preview.type,
                    message=record.error_preview.message,
                )
                if record.error_preview is not None
                else None
            ),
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


class RecentFailureItem(BaseModel):
    """Recent failed trace entry shown on the Overview panel."""

    trace_id: uuid.UUID
    root_name: str | None
    error_type: str | None
    error_message: str | None
    duration_ms: float | None
    started_at: datetime


class TraceOverviewSummaryResponse(BaseModel):
    """Windowed overview metrics returned by GET /api/v1/traces/summary."""

    window: SummaryWindow
    window_start: datetime
    window_end: datetime
    total_traces: int
    error_traces: int
    error_rate: float
    p50_duration_ms: float | None
    p95_duration_ms: float | None
    total_tokens: int
    estimated_cost_usd: float | None
    recent_failures: list[RecentFailureItem]

    @classmethod
    def from_summary(cls, summary: TraceOverviewSummary) -> TraceOverviewSummaryResponse:
        """Convert repository TraceOverviewSummary into an API response."""
        return cls(
            window=summary.window,
            window_start=summary.window_start,
            window_end=summary.window_end,
            total_traces=summary.total_traces,
            error_traces=summary.error_traces,
            error_rate=summary.error_rate,
            p50_duration_ms=summary.p50_duration_ms,
            p95_duration_ms=summary.p95_duration_ms,
            total_tokens=summary.total_tokens,
            estimated_cost_usd=summary.estimated_cost_usd,
            recent_failures=[
                RecentFailureItem(
                    trace_id=item.trace_id,
                    root_name=item.root_name,
                    error_type=item.error_type,
                    error_message=item.error_message,
                    duration_ms=item.duration_ms,
                    started_at=item.started_at,
                )
                for item in summary.recent_failures
            ],
        )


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
    "/summary",
    response_model=TraceOverviewSummaryResponse,
    responses=_READ_ERROR_RESPONSES,
    summary="Get aggregated overview metrics and recent failed traces",
)
async def get_traces_summary(
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
    window: Annotated[SummaryWindow, Query()] = SummaryWindow.H24,
) -> TraceOverviewSummaryResponse:
    """Compute windowed KPI metrics and latest 5 failed traces scoped to `auth.project_id`."""
    summary = await repo.get_overview_summary(
        session,
        project_id=auth.project_id,
        window=window,
    )
    return TraceOverviewSummaryResponse.from_summary(summary)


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


def _dt_to_utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _normalize_redaction_summary(raw: Mapping[str, object]) -> RedactionSummary:
    raw_rules = raw.get("rules_applied")
    rules: tuple[str, ...] = ()
    if isinstance(raw_rules, list | tuple):
        rules = tuple(sorted({str(r).strip() for r in raw_rules if r and str(r).strip()}))
    raw_fields = raw.get("fields_redacted", 0)
    fields_count = (
        int(raw_fields)
        if isinstance(raw_fields, int | float) and not isinstance(raw_fields, bool)
        else 0
    )
    raw_strategy = raw.get("strategy")
    strategy = str(raw_strategy) if isinstance(raw_strategy, str) and raw_strategy else None
    return RedactionSummary(
        redacted=bool(raw.get("redacted", True)),
        fields_redacted=max(0, fields_count),
        rules_applied=rules,
        strategy=strategy,
    )


def _normalize_provenance(raw: Mapping[str, object]) -> ReplayProvenance:
    raw_source = raw.get("dependency_source", DependencySource.RECORDED.value)
    try:
        dep_source = DependencySource(str(raw_source))
    except ValueError:
        dep_source = DependencySource.RECORDED
    raw_source_span = raw.get("source_span_id")
    source_span_id = (
        str(raw_source_span) if isinstance(raw_source_span, str) and raw_source_span else None
    )
    return ReplayProvenance(dependency_source=dep_source, source_span_id=source_span_id)


def _build_contract_trace(
    record: TraceSummaryRecord,
    spans: list[Span],
    events: list[Event],
) -> ContractTrace:
    if not spans:
        raise AgentReplayAPIError(
            status_code=422,
            code="empty_trace",
            message=f"Trace {record.trace.id} contains no spans to export.",
        )

    events_by_span: dict[uuid.UUID, list[ContractEvent]] = defaultdict(list)
    for evt in events:
        events_by_span[evt.span_id].append(
            ContractEvent.model_validate(
                {
                    "event_id": str(evt.id),
                    "span_id": str(evt.span_id),
                    "event_type": evt.event_type,
                    "timestamp": _dt_to_utc_iso(evt.timestamp),
                    "payload": evt.payload,
                    "attributes": dict(evt.attributes),
                }
            )
        )

    contract_spans: list[ContractSpan] = []
    for span in spans:
        usage = TokenUsage.model_validate(span.usage) if span.usage is not None else None
        error = ErrorDetail.model_validate(span.error) if span.error is not None else None
        contract_spans.append(
            ContractSpan.model_validate(
                {
                    "span_id": str(span.id),
                    "trace_id": str(span.trace_id),
                    "parent_span_id": str(span.parent_span_id) if span.parent_span_id else None,
                    "kind": span.kind,
                    "name": span.name,
                    "status": span.status,
                    "started_at": _dt_to_utc_iso(span.started_at),
                    "ended_at": _dt_to_utc_iso(span.ended_at) if span.ended_at else None,
                    "duration_ms": span.duration_ms,
                    "attributes": dict(span.attributes),
                    "provider": span.provider,
                    "model": span.model,
                    "usage": usage,
                    "input": span.input_payload,
                    "output": span.output_payload,
                    "error": error,
                    "events": events_by_span.get(span.id, ()),
                    "replay_provenance": _normalize_provenance(span.replay_provenance),
                }
            )
        )

    trace_row = record.trace
    return ContractTrace.model_validate(
        {
            "schema_version": "1.0",
            "trace_id": str(trace_row.id),
            "project_id": str(trace_row.project_id),
            "session_id": str(trace_row.session_id) if trace_row.session_id else None,
            "status": trace_row.status,
            "started_at": _dt_to_utc_iso(trace_row.started_at),
            "ended_at": _dt_to_utc_iso(trace_row.ended_at) if trace_row.ended_at else None,
            "root_span_id": str(trace_row.root_span_id),
            "spans": tuple(contract_spans),
            "resource_attributes": dict(trace_row.resource_attributes),
            "redaction_summary": _normalize_redaction_summary(trace_row.redaction_summary),
        }
    )


@router.get(
    "/{trace_id}/replay-bundle",
    responses=_READ_ERROR_RESPONSES,
    summary="Export sanitized portable .agentreplay.json replay bundle",
)
async def download_trace_replay_bundle(
    trace_id: uuid.UUID,
    auth: Annotated[AuthContext, _READ_AUTH],
    session: Annotated[AsyncSession, Depends(get_request_db_session)],
    repo: Annotated[TraceRepository, Depends(get_trace_repository)],
    store: Annotated[ArtifactStore, Depends(get_artifact_store)],
) -> Response:
    """Dereference MinIO artifacts, sanitize via Redactor, and export `.agentreplay.json`."""
    record = await repo.get_trace_summary(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    spans = await repo.list_trace_spans(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    events = await repo.list_trace_events(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )
    artifacts = await repo.list_trace_artifacts(
        session,
        project_id=auth.project_id,
        trace_id=trace_id,
    )

    raw_artifacts: dict[str, bytes] = {}
    if artifacts:
        fetched_bytes = await asyncio.gather(
            *(
                store.get_artifact_bytes(
                    object_key=art.object_key,
                    expected_sha256=art.sha256_checksum,
                )
                for art in artifacts
            )
        )
        for art, payload_bytes in zip(artifacts, fetched_bytes, strict=True):
            raw_artifacts[str(art.id)] = payload_bytes

    contract_trace = _build_contract_trace(record, spans, events)
    bundle = ReplayBundleExporter().export(contract_trace, raw_artifacts=raw_artifacts)
    encoded = json.dumps(
        bundle.model_dump(mode="json"),
        indent=2,
        ensure_ascii=False,
    ).encode("utf-8")
    return Response(
        content=encoded,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{trace_id}.agentreplay.json"',
            "X-Bundle-SHA256": bundle.bundle_sha256,
        },
    )
