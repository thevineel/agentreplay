"""Async SQLAlchemy repository for tenant-isolated trace ingestion and cursor-paginated queries."""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel
from sqlalchemy import String, and_, case, cast, exists, func, or_, select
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
from backend.database.models import Artifact, Event, Span, Trace


class SummaryWindow(StrEnum):
    """Supported lookback windows for overview summary aggregations."""

    H24 = "24h"
    D7 = "7d"
    D30 = "30d"

    def to_timedelta(self) -> timedelta:
        """Return lookback duration corresponding to this summary window."""
        if self == SummaryWindow.H24:
            return timedelta(hours=24)
        if self == SummaryWindow.D7:
            return timedelta(days=7)
        return timedelta(days=30)


class ResourceNotFoundError(Exception):
    """Raised when a trace, span, or artifact is missing or belongs to another tenant."""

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


class InvalidCursorError(Exception):
    """Raised when a caller supplies a malformed pagination cursor."""

    def __init__(self, message: str = "Invalid pagination cursor.") -> None:
        super().__init__(message)
        self.code = "invalid_cursor"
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


@dataclass(frozen=True, slots=True)
class TraceListFilters:
    """Filter parameters for keyset-paginated trace listing."""

    status: ExecutionStatus | None = None
    session_id: uuid.UUID | None = None
    model: str | None = None
    search: str | None = None
    started_after: datetime | None = None
    started_before: datetime | None = None
    min_duration_ms: float | None = None


@dataclass(frozen=True, slots=True)
class TraceErrorPreview:
    """Compact error summary extracted from a failed trace's span."""

    type: str
    message: str


@dataclass(frozen=True, slots=True)
class TraceSummaryRecord:
    """Detailed trace record plus aggregated span, model, error, and duration metadata."""

    trace: Trace
    span_count: int
    error_count: int
    duration_ms: float | None
    root_name: str | None = None
    models: tuple[str, ...] = ()
    error_preview: TraceErrorPreview | None = None


@dataclass(frozen=True, slots=True)
class TraceListPage:
    """Keyset-paginated slice of traces for a single project."""

    items: tuple[TraceSummaryRecord, ...]
    next_cursor: str | None
    has_more: bool


@dataclass(frozen=True, slots=True)
class RecentFailureRecord:
    """Latest failed trace metadata entry for the Overview recent failures panel."""

    trace_id: uuid.UUID
    root_name: str | None
    error_type: str | None
    error_message: str | None
    duration_ms: float | None
    started_at: datetime


@dataclass(frozen=True, slots=True)
class TraceOverviewSummary:
    """Windowed overview metrics aggregated across a tenant project."""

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
    recent_failures: tuple[RecentFailureRecord, ...]


@dataclass(frozen=True, slots=True)
class TraceRollupResult:
    """Reconciled aggregate trace metrics computed from all persisted spans."""

    trace_id: uuid.UUID
    project_id: uuid.UUID
    status: ExecutionStatus
    span_count: int
    error_count: int
    total_tokens: int
    estimated_cost_usd: float | None
    duration_ms: float | None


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


def encode_trace_cursor(started_at: datetime, trace_id: uuid.UUID) -> str:
    """Encode `(started_at, id)` as an opaque URL-safe base64 keyset cursor."""
    payload = json.dumps(
        {
            "started_at": started_at.astimezone(UTC).isoformat(),
            "id": str(trace_id),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_trace_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Decode and validate an opaque keyset pagination cursor."""
    cleaned = cursor.strip()
    if not cleaned:
        raise InvalidCursorError("Pagination cursor cannot be empty.")
    padded = cleaned + "=" * (-len(cleaned) % 4)
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise InvalidCursorError()
        started_raw = data.get("started_at")
        id_raw = data.get("id")
        if not isinstance(started_raw, str) or not isinstance(id_raw, str):
            raise InvalidCursorError()
        parsed_dt = datetime.fromisoformat(started_raw)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=UTC)
        else:
            parsed_dt = parsed_dt.astimezone(UTC)
        parsed_id = uuid.UUID(id_raw)
    except InvalidCursorError:
        raise
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        raise InvalidCursorError() from exc
    return parsed_dt, parsed_id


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


def _compute_duration_ms(started_at: datetime, ended_at: datetime | None) -> float | None:
    if ended_at is None:
        return None
    delta_ms = (ended_at - started_at).total_seconds() * 1000.0
    return round(max(0.0, delta_ms), 3)


def _build_span_orm(
    contract_span: ContractSpan,
    *,
    input_override: object | None = None,
    output_override: object | None = None,
    has_input_override: bool = False,
    has_output_override: bool = False,
) -> tuple[Span, list[Event]]:
    span_id = uuid.UUID(contract_span.span_id)
    trace_id = uuid.UUID(contract_span.trace_id)
    parent_span_id = (
        uuid.UUID(contract_span.parent_span_id) if contract_span.parent_span_id else None
    )

    resolved_input = (
        input_override if has_input_override else _serialize_payload(contract_span.input)
    )
    resolved_output = (
        output_override if has_output_override else _serialize_payload(contract_span.output)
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
        input_payload=resolved_input,
        output_payload=resolved_output,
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
    """Tenant-scoped SQLAlchemy persistence and query operations for telemetry."""

    async def verify_traces_owned(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_ids: set[uuid.UUID],
    ) -> dict[uuid.UUID, Trace]:
        """Verify all target trace_ids belong to `project_id` and return a map by trace_id."""
        if not trace_ids:
            return {}
        existing_traces = list(
            await session.scalars(
                select(Trace).where(
                    Trace.project_id == project_id,
                    Trace.id.in_(trace_ids),
                )
            )
        )
        traces_by_id = {t.id: t for t in existing_traces}
        missing = sorted(str(tid) for tid in trace_ids if tid not in traces_by_id)
        if missing:
            raise ResourceNotFoundError(
                message=f"Trace(s) not found in authenticated project: {', '.join(missing)}.",
                code="trace_not_found",
            )
        return traces_by_id

    async def verify_spans_owned(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        span_ids: set[uuid.UUID],
    ) -> dict[uuid.UUID, uuid.UUID]:
        """Verify all target span_ids belong to `project_id`, returning {span_id: trace_id}."""
        if not span_ids:
            return {}
        rows = (
            await session.execute(
                select(Span.id, Span.trace_id)
                .join(Trace, Trace.id == Span.trace_id)
                .where(
                    Trace.project_id == project_id,
                    Span.id.in_(span_ids),
                )
            )
        ).all()
        owned = {row.id: row.trace_id for row in rows}
        missing = sorted(str(sid) for sid in span_ids if sid not in owned)
        if missing:
            raise ResourceNotFoundError(
                message=f"Span(s) not found in authenticated project: {', '.join(missing)}.",
                code="span_not_found",
            )
        return owned

    async def insert_traces(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        traces: tuple[ContractTrace, ...],
        span_payload_overrides: dict[uuid.UUID, tuple[object | None, object | None]] | None = None,
        event_payload_overrides: dict[uuid.UUID, object | None] | None = None,
        artifacts: Sequence[Artifact] = (),
    ) -> list[PersistedTraceSummary]:
        """Persist one or more validated contract traces bound strictly to `project_id`."""
        summaries: list[PersistedTraceSummary] = []
        span_overrides = span_payload_overrides or {}
        event_overrides = event_payload_overrides or {}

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
                span_uuid = uuid.UUID(contract_span.span_id)
                override_pair = span_overrides.get(span_uuid)
                span_row, event_rows = _build_span_orm(
                    contract_span,
                    input_override=override_pair[0] if override_pair is not None else None,
                    output_override=override_pair[1] if override_pair is not None else None,
                    has_input_override=override_pair is not None,
                    has_output_override=override_pair is not None,
                )
                for event_row in event_rows:
                    if event_row.id in event_overrides:
                        event_row.payload = event_overrides[event_row.id]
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

        if artifacts:
            session.add_all(list(artifacts))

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
        span_payload_overrides: dict[uuid.UUID, tuple[object | None, object | None]] | None = None,
        event_payload_overrides: dict[uuid.UUID, object | None] | None = None,
        artifacts: Sequence[Artifact] = (),
    ) -> tuple[int, int]:
        """Append spans (and nested events) after verifying every target trace belongs to `project_id`."""
        trace_ids = {uuid.UUID(span.trace_id) for span in spans}
        traces_by_id = await self.verify_traces_owned(
            session,
            project_id=project_id,
            trace_ids=trace_ids,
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

        span_overrides = span_payload_overrides or {}
        event_overrides = event_payload_overrides or {}
        events_count = 0
        for contract_span in spans:
            span_uuid = uuid.UUID(contract_span.span_id)
            override_pair = span_overrides.get(span_uuid)
            span_row, event_rows = _build_span_orm(
                contract_span,
                input_override=override_pair[0] if override_pair is not None else None,
                output_override=override_pair[1] if override_pair is not None else None,
                has_input_override=override_pair is not None,
                has_output_override=override_pair is not None,
            )
            for event_row in event_rows:
                if event_row.id in event_overrides:
                    event_row.payload = event_overrides[event_row.id]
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

        if artifacts:
            session.add_all(list(artifacts))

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
        event_payload_overrides: dict[uuid.UUID, object | None] | None = None,
        artifacts: Sequence[Artifact] = (),
    ) -> int:
        """Append execution events after verifying every target span belongs to `project_id`."""
        span_ids = {uuid.UUID(evt.span_id) for evt in events}
        await self.verify_spans_owned(session, project_id=project_id, span_ids=span_ids)
        event_overrides = event_payload_overrides or {}

        event_rows: list[Event] = []
        for evt in events:
            evt_uuid = uuid.UUID(evt.event_id)
            resolved_payload = (
                event_overrides[evt_uuid]
                if evt_uuid in event_overrides
                else _serialize_payload(evt.payload)
            )
            event_rows.append(
                Event(
                    id=evt_uuid,
                    span_id=uuid.UUID(evt.span_id),
                    event_type=evt.event_type,
                    timestamp=parse_utc_timestamp(evt.timestamp),
                    payload=resolved_payload,
                    attributes=dict(evt.attributes),
                )
            )
        session.add_all(event_rows)

        if artifacts:
            session.add_all(list(artifacts))

        try:
            await session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                message="One or more event IDs already exist.",
                code="duplicate_resource",
            ) from exc

        return len(event_rows)

    async def list_traces(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        limit: int = 25,
        cursor: str | None = None,
        filters: TraceListFilters | None = None,
    ) -> TraceListPage:
        """List tenant traces using keyset pagination ordered by `(started_at DESC, id DESC)`."""
        resolved_filters = filters or TraceListFilters()
        span_stats = (
            select(
                Span.trace_id.label("trace_id"),
                func.count(Span.id).label("span_count"),
                func.count(Span.id)
                .filter(Span.status == ExecutionStatus.ERROR)
                .label("error_count"),
            )
            .group_by(Span.trace_id)
            .subquery()
        )

        stmt = (
            select(
                Trace,
                func.coalesce(span_stats.c.span_count, 0).label("span_count"),
                func.coalesce(span_stats.c.error_count, 0).label("error_count"),
            )
            .outerjoin(span_stats, span_stats.c.trace_id == Trace.id)
            .where(Trace.project_id == project_id)
        )

        if resolved_filters.status is not None:
            stmt = stmt.where(Trace.status == resolved_filters.status)
        if resolved_filters.session_id is not None:
            stmt = stmt.where(Trace.session_id == resolved_filters.session_id)
        if resolved_filters.started_after is not None:
            stmt = stmt.where(Trace.started_at >= resolved_filters.started_after)
        if resolved_filters.started_before is not None:
            stmt = stmt.where(Trace.started_at <= resolved_filters.started_before)
        if resolved_filters.min_duration_ms is not None:
            duration_expr = func.extract("epoch", Trace.ended_at - Trace.started_at) * 1000.0
            stmt = stmt.where(
                Trace.ended_at.is_not(None),
                duration_expr >= resolved_filters.min_duration_ms,
            )
        if resolved_filters.model:
            model_exists = exists(
                select(Span.id).where(
                    Span.trace_id == Trace.id,
                    Span.model == resolved_filters.model,
                )
            )
            stmt = stmt.where(model_exists)
        if resolved_filters.search:
            term = resolved_filters.search.strip()
            if term:
                span_name_exists = exists(
                    select(Span.id).where(
                        Span.trace_id == Trace.id,
                        Span.name.ilike(f"%{term}%"),
                    )
                )
                stmt = stmt.where(
                    or_(
                        cast(Trace.id, String).ilike(f"{term}%"),
                        cast(Trace.session_id, String).ilike(f"{term}%"),
                        span_name_exists,
                    )
                )

        if cursor is not None:
            cursor_started_at, cursor_id = decode_trace_cursor(cursor)
            stmt = stmt.where(
                or_(
                    Trace.started_at < cursor_started_at,
                    and_(
                        Trace.started_at == cursor_started_at,
                        Trace.id < cursor_id,
                    ),
                )
            )

        stmt = stmt.order_by(Trace.started_at.desc(), Trace.id.desc()).limit(limit + 1)
        rows = (await session.execute(stmt)).all()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        page_traces = [row[0] for row in page_rows]
        metadata_by_trace = await self._fetch_trace_metadata(session, page_traces)
        items = tuple(
            TraceSummaryRecord(
                trace=row[0],
                span_count=int(row[1]),
                error_count=int(row[2]),
                duration_ms=_compute_duration_ms(row[0].started_at, row[0].ended_at),
                root_name=metadata_by_trace.get(row[0].id, (None, (), None))[0],
                models=metadata_by_trace.get(row[0].id, (None, (), None))[1],
                error_preview=metadata_by_trace.get(row[0].id, (None, (), None))[2],
            )
            for row in page_rows
        )

        next_cursor: str | None = None
        if has_more and items:
            last_trace = items[-1].trace
            next_cursor = encode_trace_cursor(last_trace.started_at, last_trace.id)

        return TraceListPage(items=items, next_cursor=next_cursor, has_more=has_more)

    async def _fetch_trace_metadata(
        self,
        session: AsyncSession,
        traces: Sequence[Trace],
    ) -> dict[uuid.UUID, tuple[str | None, tuple[str, ...], TraceErrorPreview | None]]:
        """Batch-fetch root span names, distinct model names, and error previews."""
        if not traces:
            return {}

        trace_ids = [t.id for t in traces]
        root_ids = {t.id: t.root_span_id for t in traces}
        span_rows = (
            await session.execute(
                select(
                    Span.id,
                    Span.trace_id,
                    Span.parent_span_id,
                    Span.name,
                    Span.model,
                    Span.error,
                )
                .where(Span.trace_id.in_(trace_ids))
                .order_by(Span.started_at.asc(), Span.id.asc())
            )
        ).all()

        grouped: dict[uuid.UUID, list[object]] = {tid: [] for tid in trace_ids}
        for row in span_rows:
            grouped[row.trace_id].append(row)

        result: dict[uuid.UUID, tuple[str | None, tuple[str, ...], TraceErrorPreview | None]] = {}
        for trace_id, rows_for_trace in grouped.items():
            target_root_id = root_ids[trace_id]
            root_name: str | None = None
            parent_null_name: str | None = None
            first_name: str | None = None
            models_set: set[str] = set()
            root_error: TraceErrorPreview | None = None
            leaf_error: TraceErrorPreview | None = None

            for span_row in rows_for_trace:
                # Typed attributes from the SQLAlchemy Row
                s_id = span_row.id  # type: ignore[attr-defined]
                s_parent = span_row.parent_span_id  # type: ignore[attr-defined]
                s_name = span_row.name  # type: ignore[attr-defined]
                s_model = span_row.model  # type: ignore[attr-defined]
                s_error = span_row.error  # type: ignore[attr-defined]

                if first_name is None:
                    first_name = str(s_name)
                if s_parent is None and parent_null_name is None:
                    parent_null_name = str(s_name)
                if s_id == target_root_id:
                    root_name = str(s_name)
                if isinstance(s_model, str) and s_model.strip():
                    models_set.add(s_model.strip())
                if isinstance(s_error, dict):
                    preview = TraceErrorPreview(
                        type=str(s_error.get("type") or "Error"),
                        message=str(s_error.get("message") or ""),
                    )
                    if s_id == target_root_id:
                        root_error = preview
                    else:
                        leaf_error = preview

            resolved_name = root_name or parent_null_name or first_name
            resolved_error = leaf_error or root_error
            result[trace_id] = (resolved_name, tuple(sorted(models_set)), resolved_error)

        return result

    async def get_overview_summary(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        window: SummaryWindow = SummaryWindow.H24,
        now: datetime | None = None,
    ) -> TraceOverviewSummary:
        """Compute windowed volume, error rate, p50/p95 latency, tokens/cost, and recent failures."""
        window_end = (now or datetime.now(UTC)).astimezone(UTC)
        window_start = window_end - window.to_timedelta()

        duration_expr = case(
            (
                Trace.ended_at.is_not(None),
                func.greatest(
                    0.0,
                    func.extract("epoch", Trace.ended_at - Trace.started_at) * 1000.0,
                ),
            ),
            else_=None,
        )

        agg_stmt = select(
            func.count(Trace.id).label("total_traces"),
            func.count(Trace.id)
            .filter(Trace.status == ExecutionStatus.ERROR)
            .label("error_traces"),
            func.coalesce(func.sum(Trace.total_tokens), 0).label("total_tokens"),
            func.sum(Trace.estimated_cost_usd).label("estimated_cost_usd"),
            func.percentile_cont(0.5).within_group(duration_expr).label("p50_duration_ms"),
            func.percentile_cont(0.95).within_group(duration_expr).label("p95_duration_ms"),
        ).where(
            Trace.project_id == project_id,
            Trace.started_at >= window_start,
            Trace.started_at <= window_end,
        )
        agg_row = (await session.execute(agg_stmt)).one()

        total_traces = int(agg_row.total_traces or 0)
        error_traces = int(agg_row.error_traces or 0)
        error_rate = round(error_traces / total_traces, 6) if total_traces > 0 else 0.0
        total_tokens = int(agg_row.total_tokens or 0)
        raw_cost = agg_row.estimated_cost_usd
        estimated_cost_usd = round(float(raw_cost), 10) if raw_cost is not None else None
        p50 = (
            round(float(agg_row.p50_duration_ms), 3)
            if agg_row.p50_duration_ms is not None
            else None
        )
        p95 = (
            round(float(agg_row.p95_duration_ms), 3)
            if agg_row.p95_duration_ms is not None
            else None
        )

        failed_stmt = (
            select(Trace)
            .where(
                Trace.project_id == project_id,
                Trace.status == ExecutionStatus.ERROR,
                Trace.started_at >= window_start,
                Trace.started_at <= window_end,
            )
            .order_by(Trace.started_at.desc(), Trace.id.desc())
            .limit(5)
        )
        failed_traces = list(await session.scalars(failed_stmt))
        failure_meta = await self._fetch_trace_metadata(session, failed_traces)
        recent_failures = tuple(
            RecentFailureRecord(
                trace_id=trace_row.id,
                root_name=failure_meta.get(trace_row.id, (None, (), None))[0],
                error_type=(
                    err.type
                    if (err := failure_meta.get(trace_row.id, (None, (), None))[2]) is not None
                    else None
                ),
                error_message=(
                    err.message
                    if (err := failure_meta.get(trace_row.id, (None, (), None))[2]) is not None
                    else None
                ),
                duration_ms=_compute_duration_ms(trace_row.started_at, trace_row.ended_at),
                started_at=trace_row.started_at,
            )
            for trace_row in failed_traces
        )

        return TraceOverviewSummary(
            window=window,
            window_start=window_start,
            window_end=window_end,
            total_traces=total_traces,
            error_traces=error_traces,
            error_rate=error_rate,
            p50_duration_ms=p50,
            p95_duration_ms=p95,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
            recent_failures=recent_failures,
        )

    async def get_trace_summary(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> TraceSummaryRecord:
        """Fetch a single trace and summary stats strictly scoped to `project_id`."""
        span_stats = (
            select(
                Span.trace_id.label("trace_id"),
                func.count(Span.id).label("span_count"),
                func.count(Span.id)
                .filter(Span.status == ExecutionStatus.ERROR)
                .label("error_count"),
            )
            .where(Span.trace_id == trace_id)
            .group_by(Span.trace_id)
            .subquery()
        )
        stmt = (
            select(
                Trace,
                func.coalesce(span_stats.c.span_count, 0).label("span_count"),
                func.coalesce(span_stats.c.error_count, 0).label("error_count"),
            )
            .outerjoin(span_stats, span_stats.c.trace_id == Trace.id)
            .where(Trace.id == trace_id, Trace.project_id == project_id)
        )
        row = (await session.execute(stmt)).one_or_none()
        if row is None:
            raise ResourceNotFoundError(
                message=f"Trace {trace_id} not found.",
                code="trace_not_found",
            )
        meta = await self._fetch_trace_metadata(session, [row[0]])
        root_name, models, error_preview = meta.get(row[0].id, (None, (), None))
        return TraceSummaryRecord(
            trace=row[0],
            span_count=int(row[1]),
            error_count=int(row[2]),
            duration_ms=_compute_duration_ms(row[0].started_at, row[0].ended_at),
            root_name=root_name,
            models=models,
            error_preview=error_preview,
        )

    async def list_trace_spans(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> list[Span]:
        """Fetch all spans for a tenant trace ordered by `(started_at ASC, id ASC)`."""
        await self.verify_traces_owned(session, project_id=project_id, trace_ids={trace_id})
        stmt = (
            select(Span)
            .where(Span.trace_id == trace_id)
            .order_by(Span.started_at.asc(), Span.id.asc())
        )
        return list(await session.scalars(stmt))

    async def list_trace_events(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> list[Event]:
        """Fetch all execution events across a tenant trace ordered by `timestamp ASC`."""
        await self.verify_traces_owned(session, project_id=project_id, trace_ids={trace_id})
        stmt = (
            select(Event)
            .join(Span, Span.id == Event.span_id)
            .where(Span.trace_id == trace_id)
            .order_by(Event.timestamp.asc(), Event.id.asc())
        )
        return list(await session.scalars(stmt))

    async def list_trace_artifacts(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> list[Artifact]:
        """Fetch all artifact metadata rows for a tenant trace."""
        await self.verify_traces_owned(session, project_id=project_id, trace_ids={trace_id})
        stmt = (
            select(Artifact)
            .join(Span, Span.id == Artifact.span_id)
            .where(
                Artifact.project_id == project_id,
                Span.trace_id == trace_id,
            )
            .order_by(Artifact.created_at.asc(), Artifact.id.asc())
        )
        return list(await session.scalars(stmt))

    async def get_trace_artifact(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> Artifact:
        """Fetch single artifact metadata strictly scoped by `project_id` and `trace_id`."""
        stmt = (
            select(Artifact)
            .join(Span, Span.id == Artifact.span_id)
            .where(
                Artifact.id == artifact_id,
                Artifact.project_id == project_id,
                Span.trace_id == trace_id,
            )
        )
        artifact = await session.scalar(stmt)
        if artifact is None:
            raise ResourceNotFoundError(
                message=f"Artifact {artifact_id} not found for trace {trace_id}.",
                code="artifact_not_found",
            )
        return artifact

    async def reconcile_trace_rollup(
        self,
        session: AsyncSession,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> TraceRollupResult:
        """Recompute and persist trace-level aggregates from all spans in `project_id`."""
        trace_row = await session.scalar(
            select(Trace).where(Trace.id == trace_id, Trace.project_id == project_id)
        )
        if trace_row is None:
            raise ResourceNotFoundError(
                message=f"Trace {trace_id} not found.",
                code="trace_not_found",
            )

        spans = list(
            await session.scalars(
                select(Span)
                .where(Span.trace_id == trace_id)
                .order_by(Span.started_at.asc(), Span.id.asc())
            )
        )
        if not spans:
            duration_ms = _compute_duration_ms(trace_row.started_at, trace_row.ended_at)
            return TraceRollupResult(
                trace_id=trace_row.id,
                project_id=trace_row.project_id,
                status=trace_row.status,
                span_count=0,
                error_count=0,
                total_tokens=0,
                estimated_cost_usd=None,
                duration_ms=duration_ms,
            )

        total_tokens = 0
        total_cost = 0.0
        has_cost = False
        error_count = 0
        root_status: ExecutionStatus | None = None
        min_start = spans[0].started_at
        max_end: datetime | None = None

        for span in spans:
            if span.started_at < min_start:
                min_start = span.started_at
            if span.ended_at is not None and (max_end is None or span.ended_at > max_end):
                max_end = span.ended_at
            if span.id == trace_row.root_span_id:
                root_status = span.status
            if span.status == ExecutionStatus.ERROR:
                error_count += 1
            if isinstance(span.usage, dict):
                raw_total = span.usage.get("total_tokens")
                if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
                    total_tokens += int(raw_total)
                raw_cost = span.usage.get("estimated_cost_usd")
                if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
                    total_cost += float(raw_cost)
                    has_cost = True

        resolved_status = (
            ExecutionStatus.ERROR
            if error_count > 0
            else (root_status if root_status is not None else trace_row.status)
        )
        resolved_cost = round(total_cost, 10) if has_cost else None

        trace_row.started_at = min_start
        if max_end is not None and (trace_row.ended_at is None or max_end > trace_row.ended_at):
            trace_row.ended_at = max_end
        trace_row.total_tokens = total_tokens
        trace_row.estimated_cost_usd = resolved_cost
        trace_row.status = resolved_status
        await session.flush()

        return TraceRollupResult(
            trace_id=trace_row.id,
            project_id=trace_row.project_id,
            status=trace_row.status,
            span_count=len(spans),
            error_count=error_count,
            total_tokens=total_tokens,
            estimated_cost_usd=resolved_cost,
            duration_ms=_compute_duration_ms(trace_row.started_at, trace_row.ended_at),
        )
