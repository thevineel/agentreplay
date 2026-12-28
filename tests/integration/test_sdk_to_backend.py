"""End-to-end integration test: Python SDK -> FastAPI -> Redis Worker -> PostgreSQL + MinIO."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
import uvicorn
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentreplay import AgentReplay, SpanKind
from apps.worker.main import WorkerRunner, WorkerSettings
from backend.database.config import get_database_settings
from backend.database.models import ApiKey, Artifact, Organization, Project
from backend.database.session import create_async_db_engine, create_session_maker
from backend.security.api_keys import hash_api_key
from backend.services.artifacts import ArtifactStore


@dataclass(frozen=True)
class E2EContext:
    """Running FastAPI server URL plus isolated tenant credentials and clients."""

    base_url: str
    organization_id: uuid.UUID
    project_id: uuid.UUID
    raw_api_key: str
    redis_client: Redis
    session_maker: async_sessionmaker[AsyncSession]
    artifact_store: ArtifactStore


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
async def live_backend() -> AsyncIterator[E2EContext]:
    """Start live uvicorn API server, provision tenant + API key, and clean up afterwards."""
    from agentreplay_api.main import create_app

    suffix = uuid.uuid4().hex[:8]
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    db_engine = create_async_db_engine(get_database_settings())
    session_maker = create_session_maker(db_engine)
    redis_client: Redis = Redis.from_url(
        WorkerSettings().redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    artifact_store = ArtifactStore()
    await artifact_store.ensure_bucket_exists()

    raw_key = f"ar_e2e_{uuid.uuid4().hex}"
    async with session_maker() as session, session.begin():
        org = Organization(name=f"E2E Org {suffix}", slug=f"e2e-org-{suffix}")
        session.add(org)
        await session.flush()

        project = Project(organization_id=org.id, name="e2e-support", slug=f"e2e-{suffix}")
        session.add(project)
        await session.flush()

        session.add(
            ApiKey(
                project_id=project.id,
                name="E2E Key",
                key_hash=hash_api_key(raw_key),
                key_prefix=raw_key[:16],
                scopes=["traces:write", "traces:read"],
            )
        )
        await session.flush()
        org_id = org.id
        project_id = project.id

    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        ready = False
        async with httpx.AsyncClient(timeout=1.0) as probe:
            while time.monotonic() < deadline:
                try:
                    resp = await probe.get(f"{base_url}/ready")
                    if resp.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
        if not ready:
            raise RuntimeError("Live uvicorn E2E server failed to become ready within 10s.")

        yield E2EContext(
            base_url=base_url,
            organization_id=org_id,
            project_id=project_id,
            raw_api_key=raw_key,
            redis_client=redis_client,
            session_maker=session_maker,
            artifact_store=artifact_store,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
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
        await redis_client.aclose()
        await db_engine.dispose()


async def test_sdk_to_api_worker_postgres_minio_end_to_end(live_backend: E2EContext) -> None:
    """Verify full Python SDK -> FastAPI -> Redis Worker -> PostgreSQL + MinIO pipeline."""
    secret_email = "alice.customer@example.com"
    secret_api_key = "sk-proj-supersecretkey1234567890"
    large_orders_payload = {
        "orders": [
            {"order_id": f"ORD-{idx:04d}", "notes": "Order tracking details " + ("D" * 180)}
            for idx in range(250)
        ]
    }  # > 50 KB -> offloads to MinIO

    captured_trace_id: str | None = None

    with AgentReplay(
        api_key=live_backend.raw_api_key,
        endpoint=live_backend.base_url,
        project=str(live_backend.project_id),
        local_mode=False,
        batch_size=10,
        flush_interval_s=0.1,
    ) as client:
        with pytest.raises(TimeoutError, match="Warehouse RPC timed out"):
            async with client.start_as_current_span(
                "support_orchestrator",
                kind=SpanKind.AGENT,
                input_data={
                    "ticket": "TKT-900",
                    "email": secret_email,
                    "api_key": secret_api_key,
                },
            ) as root_span:
                captured_trace_id = root_span.trace_id

                async with client.start_as_current_span(
                    "draft_reply",
                    kind=SpanKind.LLM,
                    provider="openai",
                    model="gpt-4o-mini",
                    input_data={"prompt": "Look up orders for user"},
                ) as llm_span:
                    llm_span.set_usage(input_tokens=320, output_tokens=110, cost_usd=0.00021)
                    llm_span.set_output({"reply": "Checking order history now."})

                async with client.start_as_current_span(
                    "fetch_order_history",
                    kind=SpanKind.TOOL,
                    input_data={"limit": 250},
                ) as large_tool_span:
                    large_tool_span.set_output(large_orders_payload)

                async with client.start_as_current_span(
                    "notify_warehouse",
                    kind=SpanKind.TOOL,
                    input_data={"action": "notify"},
                ):
                    raise TimeoutError("Warehouse RPC timed out after 5s")

        client.flush()

    assert captured_trace_id is not None

    # Drain any pending rollup jobs (handles both host-only mode and live worker container).
    runner = WorkerRunner(
        redis_client=live_backend.redis_client,
        session_maker=live_backend.session_maker,
        artifact_store=live_backend.artifact_store,
        settings=WorkerSettings(WORKER_CONSUMER_NAME="e2e-worker", WORKER_POLL_BLOCK_MS=50),
    )
    await runner.run_once()

    # Query the live API via authenticated read endpoints and verify every invariant.
    headers = {"Authorization": f"Bearer {live_backend.raw_api_key}"}
    async with httpx.AsyncClient(base_url=live_backend.base_url, headers=headers) as http:
        list_resp = await http.get("/api/v1/traces")
        assert list_resp.status_code == 200
        items = list_resp.json()["items"]
        assert len(items) == 1
        assert items[0]["trace_id"] == captured_trace_id
        assert items[0]["status"] == "error"
        assert items[0]["span_count"] == 4
        assert items[0]["total_tokens"] == 430

        detail_resp = await http.get(f"/api/v1/traces/{captured_trace_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["estimated_cost_usd"] == pytest.approx(0.00021)
        assert detail["redaction_summary"]["redacted"] is True
        assert detail["redaction_summary"]["fields_redacted"] >= 2

        spans_resp = await http.get(f"/api/v1/traces/{captured_trace_id}/spans")
        assert spans_resp.status_code == 200
        spans = spans_resp.json()["items"]
        assert len(spans) == 4
        serialized_spans = json.dumps(spans)
        assert secret_email not in serialized_spans
        assert secret_api_key not in serialized_spans

        root_rec = next(s for s in spans if s["name"] == "support_orchestrator")
        assert root_rec["parent_span_id"] is None
        assert root_rec["input"]["api_key"] == "[REDACTED]"

        llm_rec = next(s for s in spans if s["name"] == "draft_reply")
        assert llm_rec["parent_span_id"] == root_rec["span_id"]
        assert llm_rec["usage"]["total_tokens"] == 430

        large_rec = next(s for s in spans if s["name"] == "fetch_order_history")
        assert large_rec["parent_span_id"] == root_rec["span_id"]
        assert large_rec["output"]["size_bytes"] > 45_000
        assert "artifact_id" in large_rec["output"]

        err_rec = next(s for s in spans if s["name"] == "notify_warehouse")
        assert err_rec["parent_span_id"] == root_rec["span_id"]
        assert err_rec["status"] == "error"
        assert err_rec["error"]["type"] == "TimeoutError"
        assert "Warehouse RPC timed out" in err_rec["error"]["message"]

        arts_resp = await http.get(f"/api/v1/traces/{captured_trace_id}/artifacts")
        assert arts_resp.status_code == 200
        art_items = arts_resp.json()["items"]
        assert len(art_items) == 1
        artifact_id = art_items[0]["artifact_id"]

        dl_resp = await http.get(f"/api/v1/traces/{captured_trace_id}/artifacts/{artifact_id}")
        assert dl_resp.status_code == 200
        assert dl_resp.json() == large_orders_payload

        # Verify async queued mode (`POST /api/v1/traces/batch?mode=async`) works end-to-end.
        async_trace_id = str(uuid.uuid4())
        async_root_id = str(uuid.uuid4())
        async_batch_resp = await http.post(
            "/api/v1/traces/batch?mode=async",
            json={
                "schema_version": "1.0",
                "traces": [
                    {
                        "schema_version": "1.0",
                        "trace_id": async_trace_id,
                        "project_id": str(live_backend.project_id),
                        "session_id": None,
                        "status": "ok",
                        "started_at": "2026-12-27T18:00:00.000Z",
                        "ended_at": "2026-12-27T18:00:00.250Z",
                        "root_span_id": async_root_id,
                        "spans": [
                            {
                                "span_id": async_root_id,
                                "trace_id": async_trace_id,
                                "parent_span_id": None,
                                "kind": "agent",
                                "name": "async_queued_agent",
                                "status": "ok",
                                "started_at": "2026-12-27T18:00:00.000Z",
                                "ended_at": "2026-12-27T18:00:00.250Z",
                                "duration_ms": 250.0,
                                "attributes": {},
                                "provider": None,
                                "model": None,
                                "usage": None,
                                "input": {"msg": "queued"},
                                "output": {"ok": True},
                                "error": None,
                                "events": [],
                                "replay_provenance": {
                                    "dependency_source": "recorded",
                                    "source_span_id": None,
                                },
                            }
                        ],
                        "resource_attributes": {},
                        "redaction_summary": {
                            "redacted": True,
                            "fields_redacted": 0,
                            "rules_applied": [],
                            "strategy": "redactor_v1",
                        },
                    }
                ],
            },
        )
        assert async_batch_resp.status_code == 202
        assert async_batch_resp.json()["status"] == "queued"
        assert async_batch_resp.json()["traces_queued"] == 1

        # Drain worker (or wait for containerized worker) until async batch_ingest persists trace.
        await runner.run_once()
        async_detail = await http.get(f"/api/v1/traces/{async_trace_id}")
        for _ in range(30):
            if async_detail.status_code == 200:
                break
            await runner.run_once()
            await asyncio.sleep(0.1)
            async_detail = await http.get(f"/api/v1/traces/{async_trace_id}")
        assert async_detail.status_code == 200
        assert async_detail.json()["span_count"] == 1
