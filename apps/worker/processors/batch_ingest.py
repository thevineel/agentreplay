"""Async worker processor for queued `POST /api/v1/traces/batch?mode=async` payloads."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.security.api_keys import AuthContext
from backend.services.artifacts import ArtifactStore
from backend.services.ingestion import (
    BatchTracesIngestResponse,
    BatchTracesRequest,
    IngestionService,
)
from backend.services.job_queue import JobEnvelope


async def process_batch_ingest(
    session_maker: async_sessionmaker[AsyncSession],
    job: JobEnvelope,
    *,
    artifact_store: ArtifactStore | None = None,
) -> BatchTracesIngestResponse:
    """Validate and persist a queued trace batch with full MinIO offloading."""
    org_id_raw = job.payload.get("organization_id")
    api_key_id_raw = job.payload.get("api_key_id")
    raw_scopes = job.payload.get("scopes")
    raw_traces = job.payload.get("traces")

    if not isinstance(org_id_raw, str) or not isinstance(api_key_id_raw, str):
        msg = f"batch_ingest job {job.job_id} missing tenant auth metadata."
        raise ValueError(msg)
    if not isinstance(raw_traces, list) or not raw_traces:
        msg = f"batch_ingest job {job.job_id} missing non-empty 'traces' list."
        raise ValueError(msg)

    scopes = (
        frozenset(str(item) for item in raw_scopes if isinstance(item, str))
        if isinstance(raw_scopes, list)
        else frozenset({"traces:write"})
    )
    auth = AuthContext(
        organization_id=uuid.UUID(org_id_raw),
        project_id=job.project_id,
        api_key_id=uuid.UUID(api_key_id_raw),
        scopes=scopes,
    )
    batch_request = BatchTracesRequest.model_validate(
        {
            "schema_version": "1.0",
            "traces": raw_traces,
        }
    )
    service = IngestionService(artifact_store=artifact_store)
    async with session_maker() as session:
        return await service.ingest_trace_batch(
            session,
            auth=auth,
            traces=batch_request.traces,
        )
