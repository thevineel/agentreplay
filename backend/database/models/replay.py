"""Deterministic replay run ORM model."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agentreplay_contracts.models import ReplayMode
from backend.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from backend.database.models.identity import Project
    from backend.database.models.telemetry import Trace


class ReplayStatus(StrEnum):
    """Execution lifecycle status of a deterministic replay run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Replay(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Replay execution record referencing source trace, mode, safety config, and summary."""

    __tablename__ = "replays"
    __table_args__ = (
        Index("ix_replays_project_id_created_at_desc", "project_id", text("created_at DESC")),
        Index("ix_replays_source_trace_id", "source_trace_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_trace_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("traces.id", ondelete="RESTRICT"),
        nullable=False,
    )
    result_trace_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("traces.id", ondelete="SET NULL"),
        nullable=True,
    )
    mode: Mapped[ReplayMode] = mapped_column(
        SAEnum(
            ReplayMode,
            name="replay_mode",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=ReplayMode.RECORDED,
    )
    status: Mapped[ReplayStatus] = mapped_column(
        SAEnum(
            ReplayStatus,
            name="replay_status",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=ReplayStatus.PENDING,
    )
    config: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    summary: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[Project] = relationship(back_populates="replays")
    source_trace: Mapped[Trace] = relationship(foreign_keys=[source_trace_id])
    result_trace: Mapped[Trace | None] = relationship(foreign_keys=[result_trace_id])
