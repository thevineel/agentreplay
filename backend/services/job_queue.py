"""Shared Redis Streams job queue constants, envelopes, and async producer."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis

JOBS_STREAM_KEY: Final[str] = "agentreplay:jobs"
DLQ_STREAM_KEY: Final[str] = "agentreplay:dlq"
CONSUMER_GROUP: Final[str] = "agentreplay-workers"
HEARTBEAT_KEY: Final[str] = "agentreplay:worker:heartbeat"


class JobType(StrEnum):
    """Supported asynchronous background job types."""

    TRACE_ROLLUP = "trace_rollup"
    BATCH_INGEST = "batch_ingest"


class JobEnvelope(BaseModel):
    """Serialized job payload stored on the Redis Streams queue."""

    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    job_type: JobType
    project_id: uuid.UUID
    trace_id: uuid.UUID | None = None
    payload: dict[str, object] = Field(default_factory=dict)
    attempt: int = Field(default=0, ge=0)
    max_retries: int = Field(default=3, ge=0)
    enqueued_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )


class RedisJobQueueProducer:
    """Lightweight Redis Streams producer shared by FastAPI routes and workers."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        stream_key: str = JOBS_STREAM_KEY,
        max_retries: int = 3,
    ) -> None:
        self._redis = redis_client
        self.stream_key = stream_key
        self.default_max_retries = max_retries

    async def enqueue(
        self,
        *,
        job_type: JobType | str,
        project_id: uuid.UUID,
        trace_id: uuid.UUID | None = None,
        payload: dict[str, object] | None = None,
        max_retries: int | None = None,
    ) -> tuple[JobEnvelope, str]:
        """Publish a job envelope to Redis Streams and return `(envelope, message_id)`."""
        resolved_type = JobType(job_type)
        envelope = JobEnvelope(
            job_type=resolved_type,
            project_id=project_id,
            trace_id=trace_id,
            payload=dict(payload or {}),
            max_retries=self.default_max_retries if max_retries is None else max_retries,
        )
        raw_json = json.dumps(envelope.model_dump(mode="json"), separators=(",", ":"))
        msg_id = await self._redis.xadd(
            self.stream_key,
            {
                "job_id": str(envelope.job_id),
                "job_type": envelope.job_type.value,
                "project_id": str(envelope.project_id),
                "data": raw_json,
            },
        )
        return envelope, str(msg_id)

    async def enqueue_trace_rollup(
        self,
        *,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
    ) -> tuple[JobEnvelope, str]:
        """Enqueue a trace metric/status rollup reconciliation job."""
        return await self.enqueue(
            job_type=JobType.TRACE_ROLLUP,
            project_id=project_id,
            trace_id=trace_id,
            payload={"trace_id": str(trace_id)},
        )

    async def enqueue_batch_ingest(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        api_key_id: uuid.UUID,
        scopes: tuple[str, ...],
        traces_payload: list[dict[str, object]],
    ) -> tuple[JobEnvelope, str]:
        """Enqueue an asynchronous trace batch ingestion job."""
        return await self.enqueue(
            job_type=JobType.BATCH_INGEST,
            project_id=project_id,
            trace_id=None,
            payload={
                "organization_id": str(organization_id),
                "project_id": str(project_id),
                "api_key_id": str(api_key_id),
                "scopes": list(scopes),
                "traces": traces_payload,
            },
        )
