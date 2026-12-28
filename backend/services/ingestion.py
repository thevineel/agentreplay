"""Transactional ingestion service validating v1.0 contracts and tenant isolation."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_contracts.models import (
    SCHEMA_VERSION,
    ExecutionStatus,
)
from agentreplay_contracts.models import (
    Event as ContractEvent,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)
from agentreplay_contracts.models import (
    Trace as ContractTrace,
)
from backend.repositories.traces import PersistedTraceSummary, TraceRepository
from backend.security.api_keys import AuthContext, require_auth_tenant_match
from backend.services.otlp_translator import ExportTraceServiceRequest, OTLPTranslator


class BatchTracesRequest(BaseModel):
    """Batch trace ingestion envelope matching Python SDK HTTPBatchExporter."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    traces: tuple[ContractTrace, ...] = Field(min_length=1, max_length=500)


class BatchSpansRequest(BaseModel):
    """Incremental span ingestion request bound to an existing tenant trace."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    spans: tuple[ContractSpan, ...] = Field(min_length=1, max_length=1000)


class BatchEventsRequest(BaseModel):
    """Incremental event ingestion request bound to an existing tenant span."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    events: tuple[ContractEvent, ...] = Field(min_length=1, max_length=2000)


class TraceIngestItem(BaseModel):
    """Per-trace persisted summary inside ingestion API responses."""

    trace_id: uuid.UUID
    project_id: uuid.UUID
    status: ExecutionStatus
    spans_count: int
    events_count: int
    total_tokens: int
    estimated_cost_usd: float | None = None

    @classmethod
    def from_summary(cls, summary: PersistedTraceSummary) -> TraceIngestItem:
        """Construct API response item from repository summary."""
        return cls(
            trace_id=summary.trace_id,
            project_id=summary.project_id,
            status=summary.status,
            spans_count=summary.spans_count,
            events_count=summary.events_count,
            total_tokens=summary.total_tokens,
            estimated_cost_usd=summary.estimated_cost_usd,
        )


class TraceIngestResponse(BaseModel):
    """Response for POST /api/v1/traces."""

    status: Literal["accepted"] = "accepted"
    trace: TraceIngestItem


class BatchTracesIngestResponse(BaseModel):
    """Response for POST /api/v1/traces/batch and POST /api/v1/otlp/v1/traces."""

    status: Literal["accepted"] = "accepted"
    traces_ingested: int
    spans_ingested: int
    events_ingested: int
    traces: list[TraceIngestItem]


class SpansIngestResponse(BaseModel):
    """Response for POST /api/v1/spans."""

    status: Literal["accepted"] = "accepted"
    project_id: uuid.UUID
    spans_ingested: int
    events_ingested: int


class EventsIngestResponse(BaseModel):
    """Response for POST /api/v1/events."""

    status: Literal["accepted"] = "accepted"
    project_id: uuid.UUID
    events_ingested: int


class IngestionService:
    """Coordinates contract validation, OTLP translation, tenant binding, and DB writes."""

    def __init__(
        self,
        *,
        repository: TraceRepository | None = None,
        otlp_translator: OTLPTranslator | None = None,
    ) -> None:
        self._repository = repository or TraceRepository()
        self._otlp_translator = otlp_translator or OTLPTranslator()

    async def ingest_trace(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        trace: ContractTrace,
    ) -> TraceIngestResponse:
        """Validate tenant ownership and persist a single trace atomically."""
        bound_project_id = require_auth_tenant_match(auth, trace.project_id)
        async with session.begin():
            summaries = await self._repository.insert_traces(
                session,
                project_id=bound_project_id,
                traces=(trace,),
            )
        return TraceIngestResponse(trace=TraceIngestItem.from_summary(summaries[0]))

    async def ingest_trace_batch(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        traces: tuple[ContractTrace, ...],
    ) -> BatchTracesIngestResponse:
        """Validate tenant ownership across all traces and persist atomically."""
        for trace in traces:
            require_auth_tenant_match(auth, trace.project_id)

        async with session.begin():
            summaries = await self._repository.insert_traces(
                session,
                project_id=auth.project_id,
                traces=traces,
            )

        items = [TraceIngestItem.from_summary(summary) for summary in summaries]
        return BatchTracesIngestResponse(
            traces_ingested=len(items),
            spans_ingested=sum(item.spans_count for item in items),
            events_ingested=sum(item.events_count for item in items),
            traces=items,
        )

    async def ingest_spans(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        spans: tuple[ContractSpan, ...],
    ) -> SpansIngestResponse:
        """Append spans to existing traces owned by `auth.project_id`."""
        async with session.begin():
            spans_count, events_count = await self._repository.append_spans(
                session,
                project_id=auth.project_id,
                spans=spans,
            )
        return SpansIngestResponse(
            project_id=auth.project_id,
            spans_ingested=spans_count,
            events_ingested=events_count,
        )

    async def ingest_events(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        events: tuple[ContractEvent, ...],
    ) -> EventsIngestResponse:
        """Append execution events to existing spans owned by `auth.project_id`."""
        async with session.begin():
            events_count = await self._repository.append_events(
                session,
                project_id=auth.project_id,
                events=events,
            )
        return EventsIngestResponse(
            project_id=auth.project_id,
            events_ingested=events_count,
        )

    async def ingest_otlp_traces(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        request: ExportTraceServiceRequest,
    ) -> BatchTracesIngestResponse:
        """Translate OTLP/OpenInference JSON traces and persist under `auth.project_id`."""
        translated = self._otlp_translator.translate(request, project_id=auth.project_id)
        return await self.ingest_trace_batch(session, auth=auth, traces=translated)
