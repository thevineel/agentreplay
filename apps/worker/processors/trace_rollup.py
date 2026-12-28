"""Async processor reconciling trace aggregate metrics from out-of-order spans."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.repositories.traces import TraceRepository, TraceRollupResult
from backend.services.job_queue import JobEnvelope


async def process_trace_rollup(
    session_maker: async_sessionmaker[AsyncSession],
    job: JobEnvelope,
    *,
    repository: TraceRepository | None = None,
) -> TraceRollupResult:
    """Recompute and persist trace tokens, cost, duration, and error status rollup."""
    resolved_trace_id = job.trace_id
    if resolved_trace_id is None:
        raw_tid = job.payload.get("trace_id")
        if not isinstance(raw_tid, str) or not raw_tid:
            msg = f"trace_rollup job {job.job_id} is missing 'trace_id'."
            raise ValueError(msg)
        resolved_trace_id = uuid.UUID(raw_tid)

    repo = repository or TraceRepository()
    async with session_maker() as session, session.begin():
        return await repo.reconcile_trace_rollup(
            session,
            project_id=job.project_id,
            trace_id=resolved_trace_id,
        )
