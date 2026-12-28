"""Async SQLAlchemy repository for tenant-isolated trace, span, and event ingestion."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentreplay_contracts.models import (
    Event as ContractEvent,
)
from agentreplay_contracts.models import (
    ExecutionStatus,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)
from agentreplay_contracts.models import (
    Trace as ContractTrace,
)
from backend.database.models import Event, Span, Trace


class ResourceNotFoundError(Exception):
    """Raised when a parent trace or span is missing or belongs to another tenant."""

    def __init__(self, message: str, code: str = "not_found") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ConflictError(Exception):
    """Raised when a unique key or resource state conflicts with existing data."""

    def __init__(self, message: str, code: str = "conflict") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PersistedTraceSummary:
    """Summary returned by TraceRepository after persisting a trace."""

    trace_id: uuid.UUID
    project_id: uuid.UUID
    status: ExecutionStatus
    spans_count: int
    events_count: int
    total_tokens: int
    estimated_cost_usd: float | None


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string (supporting up to 9 fractional digits)."""
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    if "." in normalized:
        head, tail = normalized.split(".", 1)
        tz_idx = max(tail.find("+"), tail.find("-"))
        frac = tail[:tz_idx]
        tz = tail[tz_idx:]
        normalized = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    return datetime.fromisoformat(normalized).astimezone(UTC)


def _serialize_payload(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def _compute_trace_aggregates(
    spans: tuple[ContractSpan, ...],
    declared_status: ExecutionStatus,
) -> tuple[ExecutionStatus, int, float | None]:
    total_tokens = 0
    total_cost = 0.0
    has_cost = False
    has_error = declared_status == ExecutionStatus.ERROR

    for span in spans:
        if span.status == ExecutionStatus.ERROR:
            has_error = True
        if span.usage is not None:
            total_tokens += span.usage.total_tokens
            if span.usage.estimated_cost_usd is not None:
                total_cost += span.usage.estimated_cost_usd
                has_cost = True

    effective_status = ExecutionStatus.ERROR if has_error else declared_status
    return effective_status, total_tokens, (round(total_cost, 10) if has_cost else None)


def _build_span_orm(contract_span: ContractSpan) -> tuple[Span, list[Event]]:
    span_id = uuid.UUID(contract_span.span_id)
    trace_id = uuid.UUID(contract_span.trace_id)
    parent_span_id = (
        uuid.UUID(contract_span.parent_span_id) if contract_span.parent_span_id else None
    )

    span_row = Span(
        id=span_id,
        trace_id=trace_id,
        parent_span_id=parent_span_id,
        kind=contract_span.kind,
        name=contract_span.name,
        status=contract_span.status,
        provider=contract_span.provider,
        model=contract_span.model,
        started_at=parse_utc_timestamp(contract_span.started_at),
        ended_at=parse_utc_timestamp(contract_span.ended_at) if contract_span.ended_at else None,
        duration_ms=contract_span.duration_ms,
        attributes=dict(contract_span.attributes),
        input_payload=_serialize_payload(contract_span.input),
        output_payload=_serialize_payload(contract_span.output),
        usage=contract_span.usage.model_dump(mode="json") if contract_span.usage else None,
        error=contract_span.error.model_dump(mode="json") if contract_span.error else None,
        replay_provenance=contract_span.replay_provenance.model_dump(mode="json"),
    )

    event_rows: list[Event] = [
        Event(
            id=uuid.UUID(evt.event_id),
            span_id=span_id,
            event_type=evt.event_type,
            timestamp=parse_utc_timestamp(evt.timestamp),
            payload=_serialize_payload(evt.payload),
            attributes=dict(evt.attributes),
        )
        for evt in contract_span.events
    ]
    return span_row, event_rows


class TraceRepository:
    """Tenant-scoped SQLAlchemy persistence operations for telemetry ingestion."""

    async def insert_traces(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        traces: tuple[ContractTrace, ...],
    ) -> list[PersistedTraceSummary]:
        """Persist one or more validated contract traces bound strictly to `project_id`."""
        summaries: list[PersistedTraceSummary] = []

        for trace in traces:
            effective_status, total_tokens, estimated_cost_usd = _compute_trace_aggregates(
                trace.spans,
                trace.status,
            )
            trace_uuid = uuid.UUID(trace.trace_id)
            trace_row = Trace(
                id=trace_uuid,
                project_id=project_id,
                session_id=uuid.UUID(trace.session_id) if trace.session_id else None,
                status=effective_status,
                started_at=parse_utc_timestamp(trace.started_at),
                ended_at=parse_utc_timestamp(trace.ended_at) if trace.ended_at else None,
                root_span_id=uuid.UUID(trace.root_span_id),
                resource_attributes=dict(trace.resource_attributes),
                redaction_summary=trace.redaction_summary.model_dump(mode="json"),
                total_tokens=total_tokens,
                estimated_cost_usd=estimated_cost_usd,
            )
            session.add(trace_row)

            event_total = 0
            for contract_span in trace.spans:
                span_row, event_rows = _build_span_orm(contract_span)
                session.add(span_row)
                session.add_all(event_rows)
                event_total += len(event_rows)

            summaries.append(
                PersistedTraceSummary(
                    trace_id=trace_uuid,
                    project_id=project_id,
                    status=effective_status,
                    spans_count=len(trace.spans),
                    events_count=event_total,
                    total_tokens=total_tokens,
                    estimated_cost_usd=estimated_cost_usd,
                )
            )

        try:
            await session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                message="One or more trace, span, or event IDs already exist.",
                code="duplicate_resource",
            ) from exc

        return summaries

    async def append_spans(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        spans: tuple[ContractSpan, ...],
    ) -> tuple[int, int]:
        """Append spans (and nested events) after verifying every target trace belongs to `project_id`."""
        trace_ids = {uuid.UUID(span.trace_id) for span in spans}
        existing_traces = list(
            await session.scalars(
                select(Trace).where(
                    Trace.project_id == project_id,
                    Trace.id.in_(trace_ids),
                )
            )
        )
        traces_by_id = {t.id: t for t in existing_traces}
        missing_trace_ids = sorted(str(tid) for tid in trace_ids if tid not in traces_by_id)
        if missing_trace_ids:
            raise ResourceNotFoundError(
                message=f"Trace(s) not found in authenticated project: {', '.join(missing_trace_ids)}.",
                code="trace_not_found",
            )

        # Verify non-null parent_span_id belongs either to this batch (same trace) or DB (same trace).
        incoming_span_trace: dict[uuid.UUID, uuid.UUID] = {
            uuid.UUID(s.span_id): uuid.UUID(s.trace_id) for s in spans
        }
        external_parent_ids: set[uuid.UUID] = {
            uuid.UUID(s.parent_span_id)
            for s in spans
            if s.parent_span_id is not None
            and uuid.UUID(s.parent_span_id) not in incoming_span_trace
        }
        existing_parents: dict[uuid.UUID, uuid.UUID] = {}
        if external_parent_ids:
            rows = (
                await session.execute(
                    select(Span.id, Span.trace_id)
                    .join(Trace, Trace.id == Span.trace_id)
                    .where(
                        Trace.project_id == project_id,
                        Span.id.in_(external_parent_ids),
                    )
                )
            ).all()
            existing_parents = {row.id: row.trace_id for row in rows}

        for span in spans:
            if span.parent_span_id is None:
                continue
            parent_uuid = uuid.UUID(span.parent_span_id)
            target_trace_uuid = uuid.UUID(span.trace_id)
            resolved_parent_trace = incoming_span_trace.get(
                parent_uuid,
                existing_parents.get(parent_uuid),
            )
            if resolved_parent_trace != target_trace_uuid:
                raise ResourceNotFoundError(
                    message=f"Parent span {parent_uuid} was not found on trace {target_trace_uuid}.",
                    code="parent_span_not_found",
                )

        events_count = 0
        for contract_span in spans:
            span_row, event_rows = _build_span_orm(contract_span)
            session.add(span_row)
            session.add_all(event_rows)
            events_count += len(event_rows)

            trace_row = traces_by_id[uuid.UUID(contract_span.trace_id)]
            if contract_span.status == ExecutionStatus.ERROR:
                trace_row.status = ExecutionStatus.ERROR
            if contract_span.usage is not None:
                trace_row.total_tokens += contract_span.usage.total_tokens
                if contract_span.usage.estimated_cost_usd is not None:
                    base_cost = trace_row.estimated_cost_usd or 0.0
                    trace_row.estimated_cost_usd = round(
                        base_cost + contract_span.usage.estimated_cost_usd,
                        10,
                    )
            if contract_span.ended_at is not None:
                candidate_end = parse_utc_timestamp(contract_span.ended_at)
                if trace_row.ended_at is None or candidate_end > trace_row.ended_at:
                    trace_row.ended_at = candidate_end

        try:
            await session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                message="One or more span or event IDs already exist.",
                code="duplicate_resource",
            ) from exc

        return len(spans), events_count

    async def append_events(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        events: tuple[ContractEvent, ...],
    ) -> int:
        """Append execution events after verifying every target span belongs to `project_id`."""
        span_ids = {uuid.UUID(evt.span_id) for evt in events}
        owned_span_ids = set(
            await session.scalars(
                select(Span.id)
                .join(Trace, Trace.id == Span.trace_id)
                .where(
                    Trace.project_id == project_id,
                    Span.id.in_(span_ids),
                )
            )
        )
        missing_span_ids = sorted(str(sid) for sid in span_ids if sid not in owned_span_ids)
        if missing_span_ids:
            raise ResourceNotFoundError(
                message=f"Span(s) not found in authenticated project: {', '.join(missing_span_ids)}.",
                code="span_not_found",
            )

        event_rows = [
            Event(
                id=uuid.UUID(evt.event_id),
                span_id=uuid.UUID(evt.span_id),
                event_type=evt.event_type,
                timestamp=parse_utc_timestamp(evt.timestamp),
                payload=_serialize_payload(evt.payload),
                attributes=dict(evt.attributes),
            )
            for evt in events
        ]
        session.add_all(event_rows)

        try:
            await session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                message="One or more event IDs already exist.",
                code="duplicate_resource",
            ) from exc

        return len(event_rows)
