"""Evaluation ORM models: immutable versioned datasets, examples, experiments, and scores."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from backend.database.models.identity import Project
    from backend.database.models.telemetry import Trace


class ExperimentStatus(StrEnum):
    """Execution lifecycle status of an evaluation experiment."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Dataset(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable versioned evaluation dataset scoped to a tenant project."""

    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "name", "version", name="uq_datasets_project_id_name_version"
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped[Project] = relationship(back_populates="datasets")
    examples: Mapped[list[DatasetExample]] = relationship(
        back_populates="dataset",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    experiments: Mapped[list[Experiment]] = relationship(back_populates="dataset")


class DatasetExample(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Single golden test case and recorded fixtures inside a Dataset version."""

    __tablename__ = "dataset_examples"
    __table_args__ = (Index("ix_dataset_examples_dataset_id", "dataset_id"),)

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_trace_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("traces.id", ondelete="SET NULL"),
        nullable=True,
    )
    input: Mapped[object] = mapped_column(JSONB, nullable=False)
    expected_output: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    fixtures: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    example_metadata: Mapped[dict[str, object]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    dataset: Mapped[Dataset] = relationship(back_populates="examples")
    source_trace: Mapped[Trace | None] = relationship()
    scores: Mapped[list[Score]] = relationship(
        back_populates="example",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Experiment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Evaluation experiment executed against a fixed Dataset version."""

    __tablename__ = "experiments"
    __table_args__ = (
        Index("ix_experiments_project_id_created_at_desc", "project_id", text("created_at DESC")),
        Index("ix_experiments_dataset_id", "dataset_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("datasets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    configuration: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[ExperimentStatus] = mapped_column(
        SAEnum(
            ExperimentStatus,
            name="experiment_status",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=ExperimentStatus.PENDING,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[Project] = relationship(back_populates="experiments")
    dataset: Mapped[Dataset] = relationship(back_populates="experiments")
    scores: Mapped[list[Score]] = relationship(
        back_populates="experiment",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Score(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Deterministic or probabilistic evaluator score for an experiment example."""

    __tablename__ = "scores"
    __table_args__ = (Index("ix_scores_experiment_id_example_id", "experiment_id", "example_id"),)

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("experiments.id", ondelete="CASCADE"),
        nullable=False,
    )
    example_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("dataset_examples.id", ondelete="CASCADE"),
        nullable=False,
    )
    evaluator: Mapped[str] = mapped_column(String(160), nullable=False)
    evaluator_version: Mapped[str] = mapped_column(String(64), nullable=False)
    probabilistic: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    score: Mapped[float] = mapped_column(Float, nullable=False)
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    annotation: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    experiment: Mapped[Experiment] = relationship(back_populates="scores")
    example: Mapped[DatasetExample] = relationship(back_populates="scores")
