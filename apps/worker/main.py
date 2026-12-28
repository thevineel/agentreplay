"""Graceful async Redis worker entrypoint with heartbeat, draining, and structured logging."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import uuid
from datetime import UTC, datetime
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from apps.worker.jobs.queue import QueuedJob, RedisJobQueue
from apps.worker.processors.batch_ingest import process_batch_ingest
from apps.worker.processors.trace_rollup import process_trace_rollup
from backend.database.session import create_async_db_engine, create_session_maker
from backend.services.artifacts import ArtifactStore
from backend.services.job_queue import (
    CONSUMER_GROUP,
    DLQ_STREAM_KEY,
    HEARTBEAT_KEY,
    JOBS_STREAM_KEY,
    JobEnvelope,
    JobType,
)


class _JSONLogFormatter(logging.Formatter):
    """Formats worker logs as compact single-line JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"))


def configure_worker_logging(level: str = "INFO") -> None:
    """Configure structured JSON logging on the worker logger."""
    logger = logging.getLogger("agentreplay.worker")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(_JSONLogFormatter())
        logger.addHandler(handler)


class WorkerSettings(BaseSettings):
    """Background worker configuration loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    stream_key: str = Field(default=JOBS_STREAM_KEY, alias="WORKER_STREAM_KEY")
    dlq_key: str = Field(default=DLQ_STREAM_KEY, alias="WORKER_DLQ_KEY")
    consumer_group: str = Field(default=CONSUMER_GROUP, alias="WORKER_CONSUMER_GROUP")
    consumer_name: str = Field(
        default_factory=lambda: f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}",
        alias="WORKER_CONSUMER_NAME",
    )
    poll_block_ms: int = Field(default=1000, ge=10, alias="WORKER_POLL_BLOCK_MS")
    batch_size: int = Field(default=20, ge=1, le=200, alias="WORKER_BATCH_SIZE")
    max_retries: int = Field(default=3, ge=0, alias="WORKER_MAX_RETRIES")
    base_backoff_s: float = Field(default=0.5, ge=0.0, alias="WORKER_BASE_BACKOFF_S")
    max_backoff_s: float = Field(default=8.0, ge=0.0, alias="WORKER_MAX_BACKOFF_S")
    heartbeat_key: str = Field(default=HEARTBEAT_KEY, alias="WORKER_HEARTBEAT_KEY")
    heartbeat_ttl_s: int = Field(default=30, ge=5, alias="WORKER_HEARTBEAT_TTL_S")
    drain_timeout_s: float = Field(default=15.0, gt=0.0, alias="WORKER_DRAIN_TIMEOUT_S")
    log_level: str = Field(default="INFO", alias="WORKER_LOG_LEVEL")


@lru_cache(maxsize=1)
def get_worker_settings() -> WorkerSettings:
    """Return cached WorkerSettings instance."""
    return WorkerSettings()


class WorkerRunner:
    """Coordinates Redis Streams job consumption, dispatching, heartbeat, and draining."""

    def __init__(
        self,
        *,
        redis_client: Redis,
        session_maker: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore | None = None,
        settings: WorkerSettings | None = None,
    ) -> None:
        self.settings = settings or WorkerSettings()
        self.redis = redis_client
        self.session_maker = session_maker
        self.artifact_store = artifact_store or ArtifactStore()
        self.queue = RedisJobQueue(
            redis_client,
            stream_key=self.settings.stream_key,
            dlq_key=self.settings.dlq_key,
            consumer_group=self.settings.consumer_group,
            consumer_name=self.settings.consumer_name,
            max_retries=self.settings.max_retries,
            base_backoff_s=self.settings.base_backoff_s,
            max_backoff_s=self.settings.max_backoff_s,
        )
        self._stop_event = asyncio.Event()
        self._in_flight: set[asyncio.Task[None]] = set()
        self.processed_count = 0
        self.failed_count = 0

    def request_shutdown(self) -> None:
        """Signal the worker loop to stop polling and drain in-flight tasks."""
        self._stop_event.set()

    async def write_heartbeat(self) -> None:
        """Publish worker health metadata to `agentreplay:worker:heartbeat` with TTL."""
        payload = json.dumps(
            {
                "worker_id": self.settings.consumer_name,
                "pid": os.getpid(),
                "active_jobs": len(self._in_flight),
                "processed_count": self.processed_count,
                "failed_count": self.failed_count,
                "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
            separators=(",", ":"),
        )
        await self.redis.set(
            self.settings.heartbeat_key,
            payload,
            ex=self.settings.heartbeat_ttl_s,
        )

    async def dispatch(self, job: JobEnvelope) -> object:
        """Route a JobEnvelope to the appropriate processor."""
        if job.job_type == JobType.TRACE_ROLLUP:
            return await process_trace_rollup(self.session_maker, job)
        return await process_batch_ingest(
            self.session_maker,
            job,
            artifact_store=self.artifact_store,
        )

    async def _run_single(self, queued: QueuedJob) -> None:
        ok = await self.queue.process_job(queued, self.dispatch)
        if ok:
            self.processed_count += 1
        else:
            self.failed_count += 1

    async def run_once(self, *, max_batches: int = 10) -> int:
        """Drain currently queued jobs synchronously (handy for integration tests)."""
        await self.write_heartbeat()
        handled = 0
        for _ in range(max_batches):
            jobs = await self.queue.consume_batch(
                count=self.settings.batch_size,
                block_ms=0,
            )
            if not jobs:
                break
            for queued in jobs:
                await self._run_single(queued)
                handled += 1
        await self.write_heartbeat()
        return handled

    async def drain_in_flight(self) -> None:
        """Await any active background tasks before exiting."""
        if not self._in_flight:
            return
        pending = list(self._in_flight)
        await asyncio.wait(pending, timeout=self.settings.drain_timeout_s)

    async def run_forever(self) -> None:
        """Poll Redis Streams continuously until `request_shutdown()` is triggered."""
        logger = logging.getLogger("agentreplay.worker")
        await self.queue.ensure_group()
        await self.write_heartbeat()
        logger.info("AgentReplay worker started consumer=%s", self.settings.consumer_name)

        try:
            while not self._stop_event.is_set():
                await self.write_heartbeat()
                jobs = await self.queue.consume_batch(
                    count=self.settings.batch_size,
                    block_ms=self.settings.poll_block_ms,
                )
                for queued in jobs:
                    if self._stop_event.is_set():
                        break
                    task = asyncio.create_task(self._run_single(queued))
                    self._in_flight.add(task)
                    task.add_done_callback(self._in_flight.discard)
                # Periodically reclaim stale jobs left by crashed workers.
                stale = await self.queue.claim_stale_jobs(min_idle_ms=60_000, count=5)
                for queued in stale:
                    if self._stop_event.is_set():
                        break
                    task = asyncio.create_task(self._run_single(queued))
                    self._in_flight.add(task)
                    task.add_done_callback(self._in_flight.discard)
        finally:
            await self.drain_in_flight()
            await self.write_heartbeat()
            logger.info(
                "AgentReplay worker stopped processed=%d failed=%d",
                self.processed_count,
                self.failed_count,
            )


async def _serve_forever() -> None:
    settings = get_worker_settings()
    configure_worker_logging(settings.log_level)
    db_engine: AsyncEngine = create_async_db_engine()
    session_maker = create_session_maker(db_engine)
    redis_client: Redis = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    runner = WorkerRunner(
        redis_client=redis_client,
        session_maker=session_maker,
        artifact_store=ArtifactStore(),
        settings=settings,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, runner.request_shutdown)

    try:
        await runner.run_forever()
    finally:
        await redis_client.aclose()
        await db_engine.dispose()


def main() -> None:
    """CLI entrypoint for `python -m apps.worker.main`."""
    asyncio.run(_serve_forever())


if __name__ == "__main__":
    main()
