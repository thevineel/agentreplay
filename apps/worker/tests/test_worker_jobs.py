"""Unit and integration tests for Redis Streams worker queue, retries, DLQ, and processors."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentreplay_contracts.models import ExecutionStatus, SpanKind
from apps.worker.jobs.queue import JobEnvelope, JobType, RedisJobQueue
from apps.worker.main import WorkerRunner, WorkerSettings, configure_worker_logging
from apps.worker.processors.batch_ingest import process_batch_ingest
from apps.worker.processors.trace_rollup import process_trace_rollup
from backend.database.config import get_database_settings
from backend.database.models import Artifact, Organization, Project, Span, Trace
from backend.database.session import create_async_db_engine, create_session_maker
from backend.services.artifacts import ArtifactStore


@pytest.fixture
async def worker_env() -> AsyncIterator[
    tuple[
        Redis, async_sessionmaker[AsyncSession], ArtifactStore, str, str, str, uuid.UUID, uuid.UUID
    ]
]:
    """Provide isolated Redis stream/DLQ/heartbeat keys, DB session maker, and tenant project."""
    suffix = uuid.uuid4().hex[:8]
    stream_key = f"agentreplay:test:jobs:{suffix}"
    dlq_key = f"agentreplay:test:dlq:{suffix}"
    hb_key = f"agentreplay:test:hb:{suffix}"

    redis_url = WorkerSettings().redis_url
    redis_client: Redis = Redis.from_url(redis_url, encoding="utf-8", decode_responses=True)
    db_engine = create_async_db_engine(get_database_settings())
    session_maker = create_session_maker(db_engine)
    artifact_store = ArtifactStore()
    await artifact_store.ensure_bucket_exists()

    async with session_maker() as session, session.begin():
        org = Organization(name=f"Worker Org {suffix}", slug=f"worker-org-{suffix}")
        session.add(org)
        await session.flush()
        proj = Project(organization_id=org.id, name="Worker Proj", slug=f"wproj-{suffix}")
        session.add(proj)
        await session.flush()
        org_id = org.id
        project_id = proj.id

    try:
        yield (
            redis_client,
            session_maker,
            artifact_store,
            stream_key,
            dlq_key,
            hb_key,
            org_id,
            project_id,
        )
    finally:
        async with session_maker() as cleanup_session, cleanup_session.begin():
            keys = list(
                await cleanup_session.scalars(
                    select(Artifact.object_key).where(Artifact.project_id == project_id)
                )
            )
            if keys:
                await asyncio.gather(
                    *(
                        asyncio.to_thread(
                            artifact_store._client.delete_object,  # type: ignore[attr-defined]
                            Bucket=artifact_store.settings.s3_bucket,
                            Key=key,
                        )
                        for key in keys
                    ),
                    return_exceptions=True,
                )
            org_row = await cleanup_session.get(Organization, org_id)
            if org_row is not None:
                await cleanup_session.delete(org_row)
        await redis_client.delete(stream_key, dlq_key, hb_key)
        await redis_client.aclose()
        await db_engine.dispose()


type WorkerTestEnv = tuple[
    Redis,
    async_sessionmaker[AsyncSession],
    ArtifactStore,
    str,
    str,
    str,
    uuid.UUID,
    uuid.UUID,
]


async def test_queue_retry_and_dlq_lifecycle(worker_env: WorkerTestEnv) -> None:
    """Verify job consumption, transient retry recovery, and DLQ routing after max_retries."""
    redis_client, _, _, stream_key, dlq_key, _, _, project_id = worker_env
    queue = RedisJobQueue(
        redis_client,
        stream_key=stream_key,
        dlq_key=dlq_key,
        consumer_group=f"grp-{uuid.uuid4().hex[:6]}",
        consumer_name="test-worker-1",
        max_retries=2,
        base_backoff_s=0.01,
        max_backoff_s=0.05,
    )

    # 1. Transient failure twice, succeeds on 3rd attempt (attempt=2).
    trace_ok_id = uuid.uuid4()
    await queue.enqueue_trace_rollup(project_id=project_id, trace_id=trace_ok_id)

    seen_attempts: list[int] = []

    async def flaky_then_ok(job: JobEnvelope) -> None:
        seen_attempts.append(job.attempt)
        if job.attempt < 2:
            raise RuntimeError("temporary connection blip")

    for _ in range(3):
        batch = await queue.consume_batch(count=5, block_ms=50)
        assert len(batch) == 1
        await queue.process_job(batch[0], flaky_then_ok)

    assert seen_attempts == [0, 1, 2]
    assert await queue.dlq_length() == 0

    # 2. Permanent failure exceeds max_retries=2 -> routed to DLQ with failure metadata.
    trace_fail_id = uuid.uuid4()
    env_fail, _ = await queue.enqueue(
        job_type=JobType.TRACE_ROLLUP,
        project_id=project_id,
        trace_id=trace_fail_id,
        payload={"trace_id": str(trace_fail_id)},
        max_retries=2,
    )

    async def always_fail(_job: JobEnvelope) -> None:
        raise ValueError("permanent schema mismatch")

    for _ in range(3):
        batch = await queue.consume_batch(count=5, block_ms=50)
        assert len(batch) == 1
        ok = await queue.process_job(batch[0], always_fail)
        assert ok is False

    assert await queue.dlq_length() == 1
    dlq_items = await queue.read_dlq()
    assert len(dlq_items) == 1
    assert dlq_items[0].job.job_id == env_fail.job_id
    assert dlq_items[0].error_type == "ValueError"
    assert "permanent schema mismatch" in dlq_items[0].error_message
    assert dlq_items[0].attempts_made == 3
    assert dlq_items[0].failed_at.endswith("Z")


async def test_trace_rollup_reconciles_out_of_order_spans(worker_env: WorkerTestEnv) -> None:
    """Verify trace_rollup reconciles stale trace totals/status after out-of-order span inserts."""
    redis_client, session_maker, artifact_store, stream_key, dlq_key, hb_key, _, project_id = (
        worker_env
    )
    t0 = datetime(2026, 12, 27, 16, 0, 0, tzinfo=UTC)
    trace_id = uuid.uuid4()
    root_span_id = uuid.uuid4()
    child_err_id = uuid.uuid4()
    child_llm_id = uuid.uuid4()

    # Insert trace with intentionally stale aggregates + child span inserted before root.
    async with session_maker() as session, session.begin():
        session.add(
            Trace(
                id=trace_id,
                project_id=project_id,
                status=ExecutionStatus.OK,
                started_at=t0 + timedelta(milliseconds=100),
                ended_at=t0 + timedelta(milliseconds=200),
                root_span_id=root_span_id,
                total_tokens=0,
                estimated_cost_usd=None,
            )
        )
        await session.flush()
        session.add_all(
            [
                Span(
                    id=child_err_id,
                    trace_id=trace_id,
                    parent_span_id=root_span_id,
                    kind=SpanKind.TOOL,
                    name="broken_tool",
                    status=ExecutionStatus.ERROR,
                    started_at=t0 + timedelta(milliseconds=500),
                    ended_at=t0 + timedelta(milliseconds=2500),
                    duration_ms=2000.0,
                    error={"type": "TimeoutError", "message": "Timed out", "retryable": True},
                    replay_provenance={"dependency_source": "recorded", "source_span_id": None},
                ),
                Span(
                    id=child_llm_id,
                    trace_id=trace_id,
                    parent_span_id=root_span_id,
                    kind=SpanKind.LLM,
                    name="llm_call",
                    status=ExecutionStatus.OK,
                    started_at=t0 + timedelta(milliseconds=100),
                    ended_at=t0 + timedelta(milliseconds=450),
                    duration_ms=350.0,
                    usage={
                        "input_tokens": 200,
                        "output_tokens": 100,
                        "total_tokens": 300,
                        "estimated_cost_usd": 0.00015,
                    },
                    replay_provenance={"dependency_source": "recorded", "source_span_id": None},
                ),
                Span(
                    id=root_span_id,
                    trace_id=trace_id,
                    parent_span_id=None,
                    kind=SpanKind.AGENT,
                    name="agent_root",
                    status=ExecutionStatus.OK,
                    started_at=t0,
                    ended_at=t0 + timedelta(milliseconds=2550),
                    duration_ms=2550.0,
                    usage={
                        "input_tokens": 50,
                        "output_tokens": 25,
                        "total_tokens": 75,
                        "estimated_cost_usd": 0.00005,
                    },
                    replay_provenance={"dependency_source": "recorded", "source_span_id": None},
                ),
            ]
        )

    configure_worker_logging("INFO")
    settings = WorkerSettings(
        WORKER_STREAM_KEY=stream_key,
        WORKER_DLQ_KEY=dlq_key,
        WORKER_HEARTBEAT_KEY=hb_key,
        WORKER_CONSUMER_GROUP=f"grp-{uuid.uuid4().hex[:6]}",
        WORKER_CONSUMER_NAME="rollup-worker",
        WORKER_BASE_BACKOFF_S=0.01,
    )
    runner = WorkerRunner(
        redis_client=redis_client,
        session_maker=session_maker,
        artifact_store=artifact_store,
        settings=settings,
    )
    await runner.queue.enqueue_trace_rollup(project_id=project_id, trace_id=trace_id)

    processed = await runner.run_once()
    assert processed == 1
    assert runner.processed_count == 1
    assert runner.failed_count == 0

    hb_raw = await redis_client.get(hb_key)
    assert isinstance(hb_raw, str)
    hb_data = json.loads(hb_raw)
    assert hb_data["worker_id"] == "rollup-worker"
    assert hb_data["processed_count"] == 1

    async with session_maker() as session:
        trace_row = await session.get(Trace, trace_id)
        assert trace_row is not None
        assert trace_row.status == ExecutionStatus.ERROR
        assert trace_row.total_tokens == 375
        assert trace_row.estimated_cost_usd == pytest.approx(0.0002)
        assert trace_row.started_at == t0
        assert trace_row.ended_at == t0 + timedelta(milliseconds=2550)

    # Direct processor invocation also works cleanly.
    res = await process_trace_rollup(
        session_maker,
        JobEnvelope(
            job_type=JobType.TRACE_ROLLUP,
            project_id=project_id,
            trace_id=trace_id,
            payload={"trace_id": str(trace_id)},
        ),
    )
    assert res.span_count == 3
    assert res.error_count == 1


async def test_batch_ingest_processor_and_graceful_loop_shutdown(
    worker_env: WorkerTestEnv,
) -> None:
    """Verify async batch_ingest processor offloads large payloads and run_forever exits cleanly."""
    (
        redis_client,
        session_maker,
        artifact_store,
        stream_key,
        dlq_key,
        hb_key,
        org_id,
        project_id,
    ) = worker_env
    trace_id = uuid.uuid4()
    root_span_id = uuid.uuid4()
    api_key_id = uuid.uuid4()
    large_output = {"items": ["M" * 200 for _ in range(150)]}  # ~30 KB > 16 KB threshold

    trace_dict: dict[str, object] = {
        "schema_version": "1.0",
        "trace_id": str(trace_id),
        "project_id": str(project_id),
        "session_id": None,
        "status": "ok",
        "started_at": "2026-12-27T17:00:00.000Z",
        "ended_at": "2026-12-27T17:00:01.000Z",
        "root_span_id": str(root_span_id),
        "resource_attributes": {"service.name": "worker-async-test"},
        "redaction_summary": {
            "redacted": True,
            "fields_redacted": 0,
            "rules_applied": [],
            "strategy": "redactor_v1",
        },
        "spans": [
            {
                "span_id": str(root_span_id),
                "trace_id": str(trace_id),
                "parent_span_id": None,
                "kind": "tool",
                "name": "heavy_tool",
                "status": "ok",
                "started_at": "2026-12-27T17:00:00.000Z",
                "ended_at": "2026-12-27T17:00:01.000Z",
                "duration_ms": 1000.0,
                "attributes": {"tool.name": "heavy_tool"},
                "provider": None,
                "model": None,
                "usage": None,
                "input": {"q": "test"},
                "output": large_output,
                "error": None,
                "events": [],
                "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
            }
        ],
    }

    settings = WorkerSettings(
        WORKER_STREAM_KEY=stream_key,
        WORKER_DLQ_KEY=dlq_key,
        WORKER_HEARTBEAT_KEY=hb_key,
        WORKER_CONSUMER_GROUP=f"grp-{uuid.uuid4().hex[:6]}",
        WORKER_CONSUMER_NAME="batch-worker",
        WORKER_POLL_BLOCK_MS=50,
    )
    runner = WorkerRunner(
        redis_client=redis_client,
        session_maker=session_maker,
        artifact_store=artifact_store,
        settings=settings,
    )
    await runner.queue.enqueue_batch_ingest(
        organization_id=org_id,
        project_id=project_id,
        api_key_id=api_key_id,
        scopes=("traces:write",),
        traces_payload=[trace_dict],
    )

    loop_task = asyncio.create_task(runner.run_forever())
    for _ in range(40):
        if runner.processed_count >= 1:
            break
        await asyncio.sleep(0.05)
    runner.request_shutdown()
    await asyncio.wait_for(loop_task, timeout=5.0)

    assert runner.processed_count == 1
    async with session_maker() as session:
        trace_row = await session.get(Trace, trace_id)
        span_row = await session.get(Span, root_span_id)
        assert trace_row is not None and span_row is not None
        assert isinstance(span_row.output_payload, dict)
        assert "artifact_id" in span_row.output_payload

    # Direct process_batch_ingest sanity check with malformed payload raises ValueError.
    with pytest.raises(ValueError, match="missing tenant auth metadata"):
        await process_batch_ingest(
            session_maker,
            JobEnvelope(
                job_type=JobType.BATCH_INGEST,
                project_id=project_id,
                payload={"traces": [trace_dict]},
            ),
        )
