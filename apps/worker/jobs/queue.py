"""Redis Streams job queue client with consumer groups, exponential backoff retries, and DLQ."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from backend.services.job_queue import (
    CONSUMER_GROUP,
    DLQ_STREAM_KEY,
    JOBS_STREAM_KEY,
    JobEnvelope,
    JobType,
    RedisJobQueueProducer,
)

_logger = logging.getLogger("agentreplay.worker")

JobHandler = Callable[[JobEnvelope], Awaitable[object]]


@dataclass(frozen=True, slots=True)
class QueuedJob:
    """Message read from Redis Streams along with its stream entry ID."""

    message_id: str
    envelope: JobEnvelope


class DeadLetterEntry(BaseModel):
    """Structured dead-letter queue record stored on `agentreplay:dlq`."""

    message_id: str
    job: JobEnvelope
    error_type: str
    error_message: str
    attempts_made: int
    failed_at: str


class RedisJobQueue(RedisJobQueueProducer):
    """Reliable Redis Streams queue supporting consumer groups, retries, and DLQ routing."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        stream_key: str = JOBS_STREAM_KEY,
        dlq_key: str = DLQ_STREAM_KEY,
        consumer_group: str = CONSUMER_GROUP,
        consumer_name: str | None = None,
        max_retries: int = 3,
        base_backoff_s: float = 0.5,
        max_backoff_s: float = 8.0,
    ) -> None:
        super().__init__(
            redis_client,
            stream_key=stream_key,
            max_retries=max_retries,
        )
        self.dlq_key = dlq_key
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name or f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s

    async def ensure_group(self) -> None:
        """Create stream and consumer group idempotently."""
        try:
            await self._redis.xgroup_create(
                name=self.stream_key,
                groupname=self.consumer_group,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    @staticmethod
    def _decode_field(fields: dict[str | bytes, str | bytes], name: str) -> str | None:
        if name in fields:
            val = fields[name]
            return val.decode("utf-8") if isinstance(val, bytes) else val
        b_name = name.encode("utf-8")
        if b_name in fields:
            val = fields[b_name]
            return val.decode("utf-8") if isinstance(val, bytes) else val
        return None

    def _parse_entry(
        self,
        raw_msg_id: str | bytes,
        fields: dict[str | bytes, str | bytes],
    ) -> QueuedJob:
        msg_id = raw_msg_id.decode("utf-8") if isinstance(raw_msg_id, bytes) else raw_msg_id
        raw_data = self._decode_field(fields, "data")
        if raw_data is None:
            raise ValueError(f"Stream message {msg_id} missing 'data' JSON field.")
        envelope = JobEnvelope.model_validate_json(raw_data)
        return QueuedJob(message_id=msg_id, envelope=envelope)

    async def consume_batch(
        self,
        *,
        count: int = 10,
        block_ms: int = 1000,
    ) -> list[QueuedJob]:
        """Read up to `count` pending/new messages for this worker consumer."""
        await self.ensure_group()
        raw: object = await self._redis.xreadgroup(
            groupname=self.consumer_group,
            consumername=self.consumer_name,
            streams={self.stream_key: ">"},
            count=count,
            block=block_ms if block_ms > 0 else None,
        )
        jobs: list[QueuedJob] = []
        if not isinstance(raw, list):
            return jobs

        for stream_entry in raw:
            if not isinstance(stream_entry, (list, tuple)) or len(stream_entry) != 2:
                continue
            entries = stream_entry[1]
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    continue
                msg_id, fields = item
                if not isinstance(msg_id, (str, bytes)) or not isinstance(fields, dict):
                    continue
                try:
                    jobs.append(self._parse_entry(msg_id, fields))
                except Exception as exc:
                    await self._route_malformed_to_dlq(msg_id, fields, exc)
                    await self.ack(msg_id.decode("utf-8") if isinstance(msg_id, bytes) else msg_id)
        return jobs

    async def claim_stale_jobs(
        self,
        *,
        min_idle_ms: int = 60_000,
        count: int = 10,
    ) -> list[QueuedJob]:
        """Reclaim orphaned PEL jobs whose original worker stopped responding."""
        await self.ensure_group()
        claimed = await self._redis.xautoclaim(
            name=self.stream_key,
            groupname=self.consumer_group,
            consumername=self.consumer_name,
            min_idle_time=min_idle_ms,
            start_id="0-0",
            count=count,
        )
        if not claimed or len(claimed) < 2:
            return []
        entries = claimed[1]
        jobs: list[QueuedJob] = []
        for msg_id, fields in entries:
            try:
                jobs.append(self._parse_entry(msg_id, fields))
            except Exception as exc:
                await self._route_malformed_to_dlq(msg_id, fields, exc)
                await self.ack(msg_id.decode("utf-8") if isinstance(msg_id, bytes) else msg_id)
        return jobs

    async def ack(self, message_id: str) -> None:
        """Acknowledge a stream message within the consumer group."""
        await self._redis.xack(self.stream_key, self.consumer_group, message_id)

    async def process_job(self, queued: QueuedJob, handler: JobHandler) -> bool:
        """Execute `handler` on `queued`; retry with exponential backoff or send to DLQ."""
        try:
            await handler(queued.envelope)
            await self.ack(queued.message_id)
            return True
        except Exception as exc:
            await self.handle_failure(queued, exc)
            return False

    async def handle_failure(self, queued: QueuedJob, exc: BaseException) -> bool:
        """Retry failed job if attempts remain, otherwise push to DLQ. Returns True if DLQ'd."""
        job = queued.envelope
        await self.ack(queued.message_id)

        if job.attempt < job.max_retries:
            delay_s = min(self.max_backoff_s, self.base_backoff_s * (2**job.attempt))
            next_job = job.model_copy(
                update={
                    "attempt": job.attempt + 1,
                    "enqueued_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            )
            if delay_s > 0.0:
                await asyncio.sleep(delay_s)
            await self._redis.xadd(
                self.stream_key,
                {
                    "job_id": str(next_job.job_id),
                    "job_type": next_job.job_type.value,
                    "project_id": str(next_job.project_id),
                    "data": json.dumps(next_job.model_dump(mode="json"), separators=(",", ":")),
                },
            )
            _logger.warning(
                "Retrying job %s (%s) attempt=%d/%d after %s: %s",
                job.job_id,
                job.job_type.value,
                next_job.attempt,
                job.max_retries,
                type(exc).__name__,
                exc,
            )
            return False

        failed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        dlq_record = DeadLetterEntry(
            message_id=queued.message_id,
            job=job,
            error_type=type(exc).__name__,
            error_message=str(exc) or type(exc).__name__,
            attempts_made=job.attempt + 1,
            failed_at=failed_at,
        )
        await self._redis.xadd(
            self.dlq_key,
            {
                "job_id": str(job.job_id),
                "job_type": job.job_type.value,
                "project_id": str(job.project_id),
                "error_type": dlq_record.error_type,
                "failed_at": failed_at,
                "data": json.dumps(dlq_record.model_dump(mode="json"), separators=(",", ":")),
            },
        )
        _logger.error(
            "Routed job %s (%s) to DLQ %s after %d attempts (%s)",
            job.job_id,
            job.job_type.value,
            self.dlq_key,
            dlq_record.attempts_made,
            dlq_record.error_type,
        )
        return True

    async def _route_malformed_to_dlq(
        self,
        raw_msg_id: str | bytes,
        fields: dict[str | bytes, str | bytes],
        exc: BaseException,
    ) -> None:
        msg_id = raw_msg_id.decode("utf-8") if isinstance(raw_msg_id, bytes) else raw_msg_id
        failed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        raw_data = self._decode_field(fields, "data") or ""
        await self._redis.xadd(
            self.dlq_key,
            {
                "message_id": msg_id,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "failed_at": failed_at,
                "raw_data": raw_data,
            },
        )

    async def dlq_length(self) -> int:
        """Return total number of entries currently in the DLQ stream."""
        return int(await self._redis.xlen(self.dlq_key))

    async def read_dlq(self, count: int = 100) -> list[DeadLetterEntry]:
        """Inspect structured DeadLetterEntry items stored on `self.dlq_key`."""
        raw: object = await self._redis.xrange(self.dlq_key, count=count)
        entries: list[DeadLetterEntry] = []
        if not isinstance(raw, list):
            return entries
        for item in raw:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            fields = item[1]
            if not isinstance(fields, dict):
                continue
            raw_data = self._decode_field(fields, "data")
            if raw_data is not None:
                entries.append(DeadLetterEntry.model_validate_json(raw_data))
        return entries


__all__ = [
    "CONSUMER_GROUP",
    "DLQ_STREAM_KEY",
    "JOBS_STREAM_KEY",
    "DeadLetterEntry",
    "JobEnvelope",
    "JobHandler",
    "JobType",
    "QueuedJob",
    "RedisJobQueue",
]
