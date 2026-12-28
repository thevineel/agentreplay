"""Telemetry ORM models (traces, spans, events, artifacts) aligned with packages/contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agentreplay_contracts.models import ExecutionStatus, SpanKind
from backend.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now

if TYPE_CHECKING:
    from backend.database.models.identity import Project


class Trace(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Multi-span execution trace scoped to a tenant project."""

    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_project_id_started_at_desc", "project_id", text("started_at DESC")),
        Index(
            "ix_traces_project_id_status_started_at_desc",
            "project_id",
            "status",
            text("started_at DESC"),
        ),
        Index("ix_traces_project_id_session_id", "project_id", "session_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(
            ExecutionStatus,
            name="execution_status",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=ExecutionStatus.UNSET,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    root_span_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    resource_attributes: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    redaction_summary: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)

    project: Mapped[Project] = relationship(back_populates="traces")
    spans: Mapped[list[Span]] = relationship(
        back_populates="trace",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Span(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Single OpenTelemetry/OpenInference-aligned execution span."""

    __tablename__ = "spans"
    __table_args__ = (
        Index("ix_spans_trace_id_parent_span_id", "trace_id", "parent_span_id"),
        Index("ix_spans_trace_id_started_at", "trace_id", "started_at"),
    )

    trace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("traces.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_span_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "spans.id",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=True,
    )
    kind: Mapped[SpanKind] = mapped_column(
        SAEnum(
            SpanKind,
            name="span_kind",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(
            ExecutionStatus,
            name="execution_status",
            create_type=False,
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=ExecutionStatus.UNSET,
    )
    provider: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model: Mapped[str | None] = mapped_column(String(180), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    attributes: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    input_payload: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    output_payload: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    usage: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    replay_provenance: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    trace: Mapped[Trace] = relationship(back_populates="spans")
    parent_span: Mapped[Span | None] = relationship(
        remote_side="Span.id",
        back_populates="child_spans",
    )
    child_spans: Mapped[list[Span]] = relationship(
        back_populates="parent_span",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    events: Mapped[list[Event]] = relationship(
        back_populates="span",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    artifacts: Mapped[list[Artifact]] = relationship(
        back_populates="span",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Event(UUIDPrimaryKeyMixin, Base):
    """Point-in-time execution event tied to a span."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_span_id_timestamp", "span_id", "timestamp"),)

    span_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("spans.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    attributes: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=text("now()"),
    )

    span: Mapped[Span] = relationship(back_populates="events")


class Artifact(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Pointer to a redacted, checksummed payload object stored in S3/MinIO."""

    __tablename__ = "artifacts"
    __table_args__ = (
        Index("ix_artifacts_span_id", "span_id"),
        UniqueConstraint("project_id", "object_key", name="uq_artifacts_project_id_object_key"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    span_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("spans.id", ondelete="CASCADE"),
        nullable=False,
    )
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(160), nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    redacted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    project: Mapped[Project] = relationship(back_populates="artifacts")
    span: Mapped[Span] = relationship(back_populates="artifacts")
