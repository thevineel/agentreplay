"""Transactional ingestion service validating v1.0 contracts and offloading large payloads."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_contracts.models import (
    SCHEMA_VERSION,
    ArtifactRef,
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
from backend.database.models import Artifact
from backend.repositories.traces import PersistedTraceSummary, TraceRepository
from backend.security.api_keys import AuthContext, require_auth_tenant_match
from backend.services.artifacts import ArtifactStore, deterministic_json_bytes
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
    trace_ids: list[uuid.UUID] = Field(default_factory=list)


class EventsIngestResponse(BaseModel):
    """Response for POST /api/v1/events."""

    status: Literal["accepted"] = "accepted"
    project_id: uuid.UUID
    events_ingested: int
    trace_ids: list[uuid.UUID] = Field(default_factory=list)


class AsyncBatchIngestResponse(BaseModel):
    """Response for asynchronous queued POST /api/v1/traces/batch?mode=async."""

    status: Literal["queued"] = "queued"
    job_id: uuid.UUID
    stream: str
    traces_queued: int


class IngestionService:
    """Coordinates contract validation, artifact offloading, OTLP translation, and DB writes."""

    def __init__(
        self,
        *,
        repository: TraceRepository | None = None,
        otlp_translator: OTLPTranslator | None = None,
        artifact_store: ArtifactStore | None = None,
    ) -> None:
        self._repository = repository or TraceRepository()
        self._otlp_translator = otlp_translator or OTLPTranslator()
        self._artifact_store = artifact_store

    async def _maybe_offload(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
        span_id: uuid.UUID,
        payload: object,
        redacted: bool,
        artifacts_out: list[Artifact],
    ) -> object:
        if payload is None or isinstance(payload, ArtifactRef):
            return payload
        store = self._artifact_store
        if store is None:
            return payload

        encoded = deterministic_json_bytes(payload)
        if len(encoded) <= store.threshold_bytes:
            return payload

        record = await store.put_json_artifact(
            organization_id=organization_id,
            project_id=project_id,
            trace_id=trace_id,
            span_id=span_id,
            payload=payload,
            redacted=redacted,
        )
        artifacts_out.append(record.db_artifact)
        return record.ref_dict()

    async def _prepare_spans_offload(
        self,
        *,
        auth: AuthContext,
        spans: tuple[ContractSpan, ...],
        redacted: bool,
    ) -> tuple[
        dict[uuid.UUID, tuple[object | None, object | None]],
        dict[uuid.UUID, object | None],
        list[Artifact],
    ]:
        span_overrides: dict[uuid.UUID, tuple[object | None, object | None]] = {}
        event_overrides: dict[uuid.UUID, object | None] = {}
        artifacts: list[Artifact] = []

        if self._artifact_store is None:
            return span_overrides, event_overrides, artifacts

        for span in spans:
            trace_uuid = uuid.UUID(span.trace_id)
            span_uuid = uuid.UUID(span.span_id)

            new_input = await self._maybe_offload(
                organization_id=auth.organization_id,
                project_id=auth.project_id,
                trace_id=trace_uuid,
                span_id=span_uuid,
                payload=span.input,
                redacted=redacted,
                artifacts_out=artifacts,
            )
            new_output = await self._maybe_offload(
                organization_id=auth.organization_id,
                project_id=auth.project_id,
                trace_id=trace_uuid,
                span_id=span_uuid,
                payload=span.output,
                redacted=redacted,
                artifacts_out=artifacts,
            )
            if new_input is not span.input or new_output is not span.output:
                span_overrides[span_uuid] = (
                    new_input.model_dump(mode="json")
                    if isinstance(new_input, BaseModel)
                    else new_input,
                    new_output.model_dump(mode="json")
                    if isinstance(new_output, BaseModel)
                    else new_output,
                )

            for evt in span.events:
                new_evt_payload = await self._maybe_offload(
                    organization_id=auth.organization_id,
                    project_id=auth.project_id,
                    trace_id=trace_uuid,
                    span_id=span_uuid,
                    payload=evt.payload,
                    redacted=redacted,
                    artifacts_out=artifacts,
                )
                if new_evt_payload is not evt.payload:
                    event_overrides[uuid.UUID(evt.event_id)] = (
                        new_evt_payload.model_dump(mode="json")
                        if isinstance(new_evt_payload, BaseModel)
                        else new_evt_payload
                    )

        return span_overrides, event_overrides, artifacts

    async def ingest_trace(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        trace: ContractTrace,
    ) -> TraceIngestResponse:
        """Validate tenant ownership, offload oversized blobs, and persist atomically."""
        bound_project_id = require_auth_tenant_match(auth, trace.project_id)
        span_overrides, event_overrides, artifacts = await self._prepare_spans_offload(
            auth=auth,
            spans=trace.spans,
            redacted=trace.redaction_summary.redacted,
        )
        async with session.begin():
            summaries = await self._repository.insert_traces(
                session,
                project_id=bound_project_id,
                traces=(trace,),
                span_payload_overrides=span_overrides,
                event_payload_overrides=event_overrides,
                artifacts=artifacts,
            )
        return TraceIngestResponse(trace=TraceIngestItem.from_summary(summaries[0]))

    async def ingest_trace_batch(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        traces: tuple[ContractTrace, ...],
    ) -> BatchTracesIngestResponse:
        """Validate tenant ownership across all traces, offload large blobs, and persist."""
        for trace in traces:
            require_auth_tenant_match(auth, trace.project_id)

        all_span_overrides: dict[uuid.UUID, tuple[object | None, object | None]] = {}
        all_event_overrides: dict[uuid.UUID, object | None] = {}
        all_artifacts: list[Artifact] = []
        for trace in traces:
            s_ov, e_ov, arts = await self._prepare_spans_offload(
                auth=auth,
                spans=trace.spans,
                redacted=trace.redaction_summary.redacted,
            )
            all_span_overrides.update(s_ov)
            all_event_overrides.update(e_ov)
            all_artifacts.extend(arts)

        async with session.begin():
            summaries = await self._repository.insert_traces(
                session,
                project_id=auth.project_id,
                traces=traces,
                span_payload_overrides=all_span_overrides,
                event_payload_overrides=all_event_overrides,
                artifacts=all_artifacts,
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
        """Append spans to existing traces owned by `auth.project_id` with offloading."""
        trace_ids = {uuid.UUID(span.trace_id) for span in spans}
        async with session.begin():
            # Verify tenant ownership BEFORE uploading any artifacts to object storage.
            await self._repository.verify_traces_owned(
                session,
                project_id=auth.project_id,
                trace_ids=trace_ids,
            )
            span_overrides, event_overrides, artifacts = await self._prepare_spans_offload(
                auth=auth,
                spans=spans,
                redacted=True,
            )
            spans_count, events_count = await self._repository.append_spans(
                session,
                project_id=auth.project_id,
                spans=spans,
                span_payload_overrides=span_overrides,
                event_payload_overrides=event_overrides,
                artifacts=artifacts,
            )
        return SpansIngestResponse(
            project_id=auth.project_id,
            spans_ingested=spans_count,
            events_ingested=events_count,
            trace_ids=sorted(trace_ids),
        )

    async def ingest_events(
        self,
        session: AsyncSession,
        *,
        auth: AuthContext,
        events: tuple[ContractEvent, ...],
    ) -> EventsIngestResponse:
        """Append execution events to existing spans owned by `auth.project_id` with offloading."""
        span_ids = {uuid.UUID(evt.span_id) for evt in events}
        async with session.begin():
            span_to_trace = await self._repository.verify_spans_owned(
                session,
                project_id=auth.project_id,
                span_ids=span_ids,
            )
            event_overrides: dict[uuid.UUID, object | None] = {}
            artifacts: list[Artifact] = []
            for evt in events:
                span_uuid = uuid.UUID(evt.span_id)
                trace_uuid = span_to_trace[span_uuid]
                new_payload = await self._maybe_offload(
                    organization_id=auth.organization_id,
                    project_id=auth.project_id,
                    trace_id=trace_uuid,
                    span_id=span_uuid,
                    payload=evt.payload,
                    redacted=True,
                    artifacts_out=artifacts,
                )
                if new_payload is not evt.payload:
                    event_overrides[uuid.UUID(evt.event_id)] = (
                        new_payload.model_dump(mode="json")
                        if isinstance(new_payload, BaseModel)
                        else new_payload
                    )
            events_count = await self._repository.append_events(
                session,
                project_id=auth.project_id,
                events=events,
                event_payload_overrides=event_overrides,
                artifacts=artifacts,
            )
        return EventsIngestResponse(
            project_id=auth.project_id,
            events_ingested=events_count,
            trace_ids=sorted(set(span_to_trace.values())),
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
