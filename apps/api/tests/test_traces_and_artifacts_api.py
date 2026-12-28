"""Integration tests for S3/MinIO artifact offloading, integrity checks, cursor pagination, and tenant reads."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentreplay_api.main import create_app
from agentreplay_contracts.models import ArtifactRef
from backend.database.models import ApiKey, Artifact, Organization, Project, Span
from backend.security.api_keys import hash_api_key
from backend.services.artifacts import ArtifactStore


@dataclass(frozen=True)
class ReadTenantFixture:
    """Isolated organization, two projects, and scoped keys for read & artifact tests."""

    org_id: uuid.UUID
    project_a_id: uuid.UUID
    project_b_id: uuid.UUID
    key_a_full: str
    key_a_write_only: str
    key_b_full: str


type ReadApiEnv = tuple[
    httpx.AsyncClient,
    async_sessionmaker[AsyncSession],
    ReadTenantFixture,
    ArtifactStore,
]


@pytest.fixture
async def read_api_env() -> AsyncIterator[ReadApiEnv]:
    """Boot FastAPI app, provision two isolated tenants, and clean up DB + MinIO objects afterwards."""
    app = create_app()
    suffix = uuid.uuid4().hex[:8]

    async with app.router.lifespan_context(app):
        artifact_store: ArtifactStore = app.state.artifact_store
        await artifact_store.ensure_bucket_exists()
        session_maker: async_sessionmaker[AsyncSession] = app.state.session_maker

        async with session_maker() as session, session.begin():
            org = Organization(name=f"Read Org {suffix}", slug=f"read-org-{suffix}")
            session.add(org)
            await session.flush()

            proj_a = Project(organization_id=org.id, name="Read Proj A", slug=f"rproj-a-{suffix}")
            proj_b = Project(organization_id=org.id, name="Read Proj B", slug=f"rproj-b-{suffix}")
            session.add_all([proj_a, proj_b])
            await session.flush()

            raw_a_full = f"ar_read_af_{uuid.uuid4().hex}"
            raw_a_write = f"ar_read_aw_{uuid.uuid4().hex}"
            raw_b_full = f"ar_read_bf_{uuid.uuid4().hex}"

            session.add_all(
                [
                    ApiKey(
                        project_id=proj_a.id,
                        name="Proj A Full",
                        key_hash=hash_api_key(raw_a_full),
                        key_prefix=raw_a_full[:16],
                        scopes=["traces:write", "traces:read"],
                    ),
                    ApiKey(
                        project_id=proj_a.id,
                        name="Proj A Write Only",
                        key_hash=hash_api_key(raw_a_write),
                        key_prefix=raw_a_write[:16],
                        scopes=["traces:write"],
                    ),
                    ApiKey(
                        project_id=proj_b.id,
                        name="Proj B Full",
                        key_hash=hash_api_key(raw_b_full),
                        key_prefix=raw_b_full[:16],
                        scopes=["traces:write", "traces:read"],
                    ),
                ]
            )
            await session.flush()

            tenant = ReadTenantFixture(
                org_id=org.id,
                project_a_id=proj_a.id,
                project_b_id=proj_b.id,
                key_a_full=raw_a_full,
                key_a_write_only=raw_a_write,
                key_b_full=raw_b_full,
            )

        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            try:
                yield client, session_maker, tenant, artifact_store
            finally:
                async with session_maker() as cleanup_session, cleanup_session.begin():
                    object_keys = list(
                        await cleanup_session.scalars(
                            select(Artifact.object_key).where(
                                Artifact.project_id.in_([tenant.project_a_id, tenant.project_b_id])
                            )
                        )
                    )
                    if object_keys:
                        await asyncio.gather(
                            *(
                                asyncio.to_thread(
                                    artifact_store._client.delete_object,  # type: ignore[attr-defined]
                                    Bucket=artifact_store.settings.s3_bucket,
                                    Key=obj_key,
                                )
                                for obj_key in object_keys
                            ),
                            return_exceptions=True,
                        )
                    org_row = await cleanup_session.get(Organization, tenant.org_id)
                    if org_row is not None:
                        await cleanup_session.delete(org_row)


def _auth(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _make_trace_payload(
    *,
    project_id: uuid.UUID,
    started_at: datetime,
    duration_ms: float = 500.0,
    status: str = "ok",
    session_id: uuid.UUID | None = None,
    root_name: str = "agent_root",
    child_name: str = "llm_step",
    model: str = "gpt-4o-mini",
    small_input: object = None,
    large_output: object = None,
    extra_events: list[dict[str, object]] | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, dict[str, object]]:
    trace_id = uuid.uuid4()
    root_span_id = uuid.uuid4()
    child_span_id = uuid.uuid4()
    ended_at = started_at + timedelta(milliseconds=duration_ms)

    start_iso = started_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    mid_iso = (
        (started_at + timedelta(milliseconds=min(50.0, duration_ms / 2.0)))
        .astimezone(UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )
    end_iso = ended_at.astimezone(UTC).isoformat().replace("+00:00", "Z")

    child_error = (
        {
            "type": "ToolError",
            "message": "Simulated span failure",
            "stacktrace": None,
            "retryable": False,
        }
        if status == "error"
        else None
    )

    payload: dict[str, object] = {
        "schema_version": "1.0",
        "trace_id": str(trace_id),
        "project_id": str(project_id),
        "session_id": str(session_id) if session_id else None,
        "status": status,
        "started_at": start_iso,
        "ended_at": end_iso,
        "root_span_id": str(root_span_id),
        "resource_attributes": {"service.name": "test-suite"},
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
                "kind": "agent",
                "name": root_name,
                "status": "ok",
                "started_at": start_iso,
                "ended_at": end_iso,
                "duration_ms": duration_ms,
                "attributes": {"openinference.span.kind": "AGENT"},
                "provider": None,
                "model": None,
                "usage": None,
                "input": small_input if small_input is not None else {"prompt": "small query"},
                "output": {"ok": True},
                "error": None,
                "events": [],
                "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
            },
            {
                "span_id": str(child_span_id),
                "trace_id": str(trace_id),
                "parent_span_id": str(root_span_id),
                "kind": "llm",
                "name": child_name,
                "status": status,
                "started_at": mid_iso,
                "ended_at": end_iso,
                "duration_ms": max(0.0, duration_ms - 50.0),
                "attributes": {"openinference.span.kind": "LLM", "llm.model_name": model},
                "provider": "openai",
                "model": model,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "total_tokens": 150,
                    "estimated_cost_usd": 0.0001,
                },
                "input": {"messages": [{"role": "user", "content": "hi"}]},
                "output": large_output if large_output is not None else {"text": "short reply"},
                "error": child_error,
                "events": extra_events
                if extra_events is not None
                else [
                    {
                        "event_id": str(uuid.uuid4()),
                        "span_id": str(child_span_id),
                        "event_type": "llm.done",
                        "timestamp": end_iso,
                        "payload": {"finish_reason": "stop"},
                    }
                ],
                "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
            },
        ],
    }
    return trace_id, root_span_id, child_span_id, payload


async def test_small_inline_vs_large_200kb_offload_and_retrieval(read_api_env: ReadApiEnv) -> None:
    """Verify <16 KB spans stay inline while >200 KB payloads offload to MinIO with SHA-256 verification."""
    client, session_maker, tenant, _ = read_api_env
    now = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)

    # Create a >200 KB JSON payload for the child span output and a >20 KB event payload.
    large_blob = {
        "records": [{"idx": i, "content": "X" * 200} for i in range(950)],
        "summary": "200kb+ payload",
    }
    large_event_blob = {"chunks": ["chunk-" + ("Y" * 500) for _ in range(50)]}
    child_id_holder = uuid.uuid4()
    trace_id, root_span_id, child_span_id, payload = _make_trace_payload(
        project_id=tenant.project_a_id,
        started_at=now,
        large_output=large_blob,
        extra_events=[],
    )
    _ = child_id_holder

    # Attach an oversized event cleanly targeting child_span_id.
    spans_list = payload["spans"]
    assert isinstance(spans_list, list)
    large_event_id = uuid.uuid4()
    spans_list[1]["events"] = [
        {
            "event_id": str(large_event_id),
            "span_id": str(child_span_id),
            "event_type": "tool.large_dump",
            "timestamp": now.isoformat().replace("+00:00", "Z"),
            "payload": large_event_blob,
        }
    ]

    ingest_resp = await client.post(
        "/api/v1/traces",
        json=payload,
        headers=_auth(tenant.key_a_full),
    )
    assert ingest_resp.status_code == 201

    # Verify DB state: small root span stayed inline; large child output & event became ArtifactRefs.
    async with session_maker() as session:
        root_span = await session.get(Span, root_span_id)
        child_span = await session.get(Span, child_span_id)
        assert root_span is not None and child_span is not None
        assert root_span.input_payload == {"prompt": "small query"}
        assert root_span.output_payload == {"ok": True}

        assert isinstance(child_span.output_payload, dict)
        validated_ref = ArtifactRef.model_validate(child_span.output_payload)
        assert validated_ref.size_bytes > 200_000
        assert validated_ref.redacted is True
        assert validated_ref.object_key.startswith(
            f"{tenant.org_id}/{tenant.project_a_id}/{trace_id}/{child_span_id}/"
        )

    # Verify GET /traces/{id}/artifacts lists both offloaded artifacts.
    arts_resp = await client.get(
        f"/api/v1/traces/{trace_id}/artifacts",
        headers=_auth(tenant.key_a_full),
    )
    assert arts_resp.status_code == 200
    items = arts_resp.json()["items"]
    assert len(items) == 2

    # Verify GET /traces/{id}/spans & /events return the ArtifactRef placeholders cleanly.
    spans_resp = await client.get(
        f"/api/v1/traces/{trace_id}/spans",
        headers=_auth(tenant.key_a_full),
    )
    assert spans_resp.status_code == 200
    span_items = spans_resp.json()["items"]
    assert [s["span_id"] for s in span_items] == [str(root_span_id), str(child_span_id)]
    assert span_items[1]["output"]["artifact_id"] == validated_ref.artifact_id

    events_resp = await client.get(
        f"/api/v1/traces/{trace_id}/events",
        headers=_auth(tenant.key_a_full),
    )
    assert events_resp.status_code == 200
    event_items = events_resp.json()["items"]
    assert len(event_items) == 1
    assert "artifact_id" in event_items[0]["payload"]

    # Download the 200 KB artifact and verify exact round-trip + SHA-256 header.
    dl_resp = await client.get(
        f"/api/v1/traces/{trace_id}/artifacts/{validated_ref.artifact_id}",
        headers=_auth(tenant.key_a_full),
    )
    assert dl_resp.status_code == 200
    assert dl_resp.headers["X-Artifact-SHA256"] == validated_ref.sha256_checksum
    assert hashlib.sha256(dl_resp.content).hexdigest() == validated_ref.sha256_checksum
    assert dl_resp.json() == large_blob


async def test_artifact_tamper_rejected_with_integrity_error(read_api_env: ReadApiEnv) -> None:
    """Verify overwriting MinIO bytes triggers 502 artifact_integrity_error instead of returning tampered data."""
    client, _, tenant, artifact_store = read_api_env
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=UTC)

    large_blob = {"secret_free_payload": "Z" * 30_000}
    trace_id, _, _, payload = _make_trace_payload(
        project_id=tenant.project_a_id,
        started_at=now,
        large_output=large_blob,
    )
    resp = await client.post("/api/v1/traces", json=payload, headers=_auth(tenant.key_a_full))
    assert resp.status_code == 201

    arts_resp = await client.get(
        f"/api/v1/traces/{trace_id}/artifacts",
        headers=_auth(tenant.key_a_full),
    )
    assert arts_resp.status_code == 200
    art = arts_resp.json()["items"][0]

    # Tamper directly with the stored MinIO object.
    await asyncio.to_thread(
        artifact_store._client.put_object,
        Bucket=artifact_store.settings.s3_bucket,
        Key=art["object_key"],
        Body=b'{"tampered": true}',
        ContentType="application/json",
        Metadata={"sha256": art["sha256_checksum"]},
    )

    dl_resp = await client.get(
        f"/api/v1/traces/{trace_id}/artifacts/{art['artifact_id']}",
        headers=_auth(tenant.key_a_full),
    )
    assert dl_resp.status_code == 502
    assert dl_resp.json()["error"]["code"] == "artifact_integrity_error"


async def test_cursor_pagination_and_filters_across_32_traces(read_api_env: ReadApiEnv) -> None:
    """Seed 32 varied traces, walk all pages with limit=10, and verify all query filters."""
    client, _, tenant, _ = read_api_env
    base_time = datetime(2026, 12, 27, 14, 0, 0, tzinfo=UTC)
    session_alpha = uuid.uuid4()
    session_beta = uuid.uuid4()

    created_ids: list[str] = []
    batch_traces: list[dict[str, object]] = []
    for i in range(32):
        # Include intentional timestamp ties on indices 4 & 5 to exercise id DESC tie-breaker.
        offset_secs = 4 if i == 5 else i
        started = base_time + timedelta(seconds=offset_secs)
        status = "error" if i % 4 == 0 else "ok"
        model = "claude-sonnet-4-5" if i % 3 == 0 else "gpt-4o-mini"
        sess = session_alpha if i < 6 else session_beta
        duration_ms = 2000.0 if i >= 28 else 300.0
        root_name = "billing_special_agent" if i in (10, 11) else f"agent_worker_{i:02d}"

        tid, _, _, trace_payload = _make_trace_payload(
            project_id=tenant.project_a_id,
            started_at=started,
            duration_ms=duration_ms,
            status=status,
            session_id=sess,
            root_name=root_name,
            model=model,
        )
        created_ids.append(str(tid))
        batch_traces.append(trace_payload)

    ingest_resp = await client.post(
        "/api/v1/traces/batch",
        json={"schema_version": "1.0", "traces": batch_traces},
        headers=_auth(tenant.key_a_full),
    )
    assert ingest_resp.status_code == 202

    # Walk all pages with limit=10 -> 10 + 10 + 10 + 2 = 32 unique IDs.
    seen_ids: list[str] = []
    cursor: str | None = None
    page_sizes: list[int] = []
    while True:
        params: dict[str, str | int] = {"limit": 10}
        if cursor is not None:
            params["cursor"] = cursor
        page_resp = await client.get(
            "/api/v1/traces", params=params, headers=_auth(tenant.key_a_full)
        )
        assert page_resp.status_code == 200
        page = page_resp.json()
        page_sizes.append(len(page["items"]))
        seen_ids.extend(item["trace_id"] for item in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"] is not None
        cursor = page["next_cursor"]

    assert page_sizes == [10, 10, 10, 2]
    assert len(seen_ids) == 32
    assert set(seen_ids) == set(created_ids)

    # Invalid cursor -> 422 invalid_cursor.
    bad_cursor = await client.get(
        "/api/v1/traces",
        params={"cursor": "not-valid-base64-json"},
        headers=_auth(tenant.key_a_full),
    )
    assert bad_cursor.status_code == 422
    assert bad_cursor.json()["error"]["code"] == "invalid_cursor"

    # Filter checks:
    err_resp = await client.get(
        "/api/v1/traces",
        params={"status": "error", "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert len(err_resp.json()["items"]) == 8

    sess_resp = await client.get(
        "/api/v1/traces",
        params={"session_id": str(session_alpha), "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert len(sess_resp.json()["items"]) == 6

    model_resp = await client.get(
        "/api/v1/traces",
        params={"model": "claude-sonnet-4-5", "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert len(model_resp.json()["items"]) == 11  # indices 0,3,6,...,30

    search_name_resp = await client.get(
        "/api/v1/traces",
        params={"search": "billing_special", "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert len(search_name_resp.json()["items"]) == 2

    target_prefix = created_ids[0][:13]
    search_id_resp = await client.get(
        "/api/v1/traces",
        params={"search": target_prefix, "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert [item["trace_id"] for item in search_id_resp.json()["items"]] == [created_ids[0]]

    dur_resp = await client.get(
        "/api/v1/traces",
        params={"min_duration_ms": 1500.0, "limit": 50},
        headers=_auth(tenant.key_a_full),
    )
    assert len(dur_resp.json()["items"]) == 4  # indices 28,29,30,31

    window_resp = await client.get(
        "/api/v1/traces",
        params={
            "started_after": (base_time + timedelta(seconds=20)).isoformat(),
            "started_before": (base_time + timedelta(seconds=25)).isoformat(),
            "limit": 50,
        },
        headers=_auth(tenant.key_a_full),
    )
    assert len(window_resp.json()["items"]) == 6  # seconds 20..25 inclusive

    # Single trace detail summary check.
    detail_resp = await client.get(
        f"/api/v1/traces/{created_ids[0]}",
        headers=_auth(tenant.key_a_full),
    )
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["span_count"] == 2
    assert detail["error_count"] == 1
    assert detail["duration_ms"] == pytest.approx(300.0)


async def test_cross_tenant_read_isolation_and_scope_enforcement(read_api_env: ReadApiEnv) -> None:
    """Verify Project B receives empty list and 404 for Project A traces/spans/events/artifacts."""
    client, _, tenant, _ = read_api_env
    now = datetime(2026, 12, 27, 15, 0, 0, tzinfo=UTC)
    large_blob = {"data": "A" * 25_000}

    trace_id, _, _, payload = _make_trace_payload(
        project_id=tenant.project_a_id,
        started_at=now,
        large_output=large_blob,
    )
    create_resp = await client.post(
        "/api/v1/traces", json=payload, headers=_auth(tenant.key_a_full)
    )
    assert create_resp.status_code == 201

    arts_resp = await client.get(
        f"/api/v1/traces/{trace_id}/artifacts",
        headers=_auth(tenant.key_a_full),
    )
    artifact_id = arts_resp.json()["items"][0]["artifact_id"]

    # Write-only key lacks traces:read -> 403 insufficient_scope.
    write_only_resp = await client.get("/api/v1/traces", headers=_auth(tenant.key_a_write_only))
    assert write_only_resp.status_code == 403
    assert write_only_resp.json()["error"]["code"] == "insufficient_scope"

    # Project B sees zero Project A traces in list endpoint.
    list_b = await client.get("/api/v1/traces", headers=_auth(tenant.key_b_full))
    assert list_b.status_code == 200
    assert list_b.json()["items"] == []
    assert list_b.json()["has_more"] is False

    # Project B gets 404 on every trace-scoped read/download route for Project A's trace.
    for path in (
        f"/api/v1/traces/{trace_id}",
        f"/api/v1/traces/{trace_id}/spans",
        f"/api/v1/traces/{trace_id}/events",
        f"/api/v1/traces/{trace_id}/artifacts",
        f"/api/v1/traces/{trace_id}/artifacts/{artifact_id}",
    ):
        resp = await client.get(path, headers=_auth(tenant.key_b_full))
        assert resp.status_code == 404


async def test_overview_summary_metrics_windows_and_tenant_isolation(
    read_api_env: ReadApiEnv,
) -> None:
    """Verify GET /api/v1/traces/summary percentiles, error rates, windows, and tenant isolation."""
    client, _, tenant, _ = read_api_env
    now = datetime.now(UTC)

    # Empty project summary returns clean zeros & no recent failures.
    empty_resp = await client.get(
        "/api/v1/traces/summary",
        params={"window": "24h"},
        headers=_auth(tenant.key_a_full),
    )
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    assert empty_body["total_traces"] == 0
    assert empty_body["error_traces"] == 0
    assert empty_body["error_rate"] == 0.0
    assert empty_body["p50_duration_ms"] is None
    assert empty_body["p95_duration_ms"] is None
    assert empty_body["total_tokens"] == 0
    assert empty_body["recent_failures"] == []

    # Seed traces across windows:
    # - 4 within last 24h (2 ok at 200ms & 400ms, 2 error at 600ms & 1200ms)
    # - 1 within 7d (3 days ago, error, 900ms)
    # - 1 within 30d (15 days ago, ok, 300ms)
    # - 1 outside 30d (40 days ago, error, 5000ms)
    specs = [
        (now - timedelta(hours=1), 200.0, "ok", "agent_ok_1", "gpt-4o-mini"),
        (now - timedelta(hours=2), 400.0, "ok", "agent_ok_2", "gemini-2.5-flash"),
        (now - timedelta(hours=3), 600.0, "error", "agent_fail_recent_2", "gpt-4o-mini"),
        (now - timedelta(minutes=20), 1200.0, "error", "agent_fail_recent_1", "gemini-2.5-flash"),
        (now - timedelta(days=3), 900.0, "error", "agent_fail_7d", "gpt-4o-mini"),
        (now - timedelta(days=15), 300.0, "ok", "agent_ok_30d", "claude-sonnet-4-5"),
        (now - timedelta(days=40), 5000.0, "error", "agent_fail_old", "gpt-4o-mini"),
    ]
    batch_payload = [
        _make_trace_payload(
            project_id=tenant.project_a_id,
            started_at=started,
            duration_ms=dur,
            status=status,
            root_name=name,
            model=model,
        )[3]
        for started, dur, status, name, model in specs
    ]

    ingest_resp = await client.post(
        "/api/v1/traces/batch",
        json={"schema_version": "1.0", "traces": batch_payload},
        headers=_auth(tenant.key_a_full),
    )
    assert ingest_resp.status_code == 202

    # 24h summary -> 4 traces, 2 errors, rate 0.5, 600 tokens, cost 0.0004, p50=500ms, p95=1110ms.
    resp_24h = await client.get(
        "/api/v1/traces/summary",
        params={"window": "24h"},
        headers=_auth(tenant.key_a_full),
    )
    assert resp_24h.status_code == 200
    s24 = resp_24h.json()
    assert s24["window"] == "24h"
    assert s24["total_traces"] == 4
    assert s24["error_traces"] == 2
    assert s24["error_rate"] == pytest.approx(0.5)
    assert s24["total_tokens"] == 600
    assert s24["estimated_cost_usd"] == pytest.approx(0.0004)
    assert s24["p50_duration_ms"] == pytest.approx(500.0)
    assert s24["p95_duration_ms"] == pytest.approx(1110.0)
    assert [f["root_name"] for f in s24["recent_failures"]] == [
        "agent_fail_recent_1",
        "agent_fail_recent_2",
    ]
    assert s24["recent_failures"][0]["error_type"] == "ToolError"
    assert s24["recent_failures"][0]["error_message"] == "Simulated span failure"

    # 7d summary -> 5 traces, 3 errors.
    resp_7d = await client.get(
        "/api/v1/traces/summary",
        params={"window": "7d"},
        headers=_auth(tenant.key_a_full),
    )
    assert resp_7d.status_code == 200
    assert resp_7d.json()["total_traces"] == 5
    assert resp_7d.json()["error_traces"] == 3

    # 30d summary -> 6 traces, 3 errors (40d trace excluded).
    resp_30d = await client.get(
        "/api/v1/traces/summary",
        params={"window": "30d"},
        headers=_auth(tenant.key_a_full),
    )
    assert resp_30d.status_code == 200
    assert resp_30d.json()["total_traces"] == 6
    assert resp_30d.json()["error_traces"] == 3

    # Enriched list_traces returns root_name, models, and error_preview.
    list_resp = await client.get(
        "/api/v1/traces",
        params={"limit": 5},
        headers=_auth(tenant.key_a_full),
    )
    assert list_resp.status_code == 200
    first_item = list_resp.json()["items"][0]
    assert first_item["root_name"] == "agent_fail_recent_1"
    assert first_item["models"] == ["gemini-2.5-flash"]
    assert first_item["error_preview"] == {
        "type": "ToolError",
        "message": "Simulated span failure",
    }

    # Tenant isolation & RBAC checks.
    bad_win = await client.get(
        "/api/v1/traces/summary",
        params={"window": "90d"},
        headers=_auth(tenant.key_a_full),
    )
    assert bad_win.status_code == 422

    write_only = await client.get(
        "/api/v1/traces/summary",
        headers=_auth(tenant.key_a_write_only),
    )
    assert write_only.status_code == 403

    tenant_b = await client.get(
        "/api/v1/traces/summary",
        params={"window": "30d"},
        headers=_auth(tenant.key_b_full),
    )
    assert tenant_b.status_code == 200
    assert tenant_b.json()["total_traces"] == 0
    assert tenant_b.json()["recent_failures"] == []


async def test_replay_bundle_export_dereferences_minio_and_enforces_tenant_isolation(
    read_api_env: ReadApiEnv,
) -> None:
    """Verify GET /api/v1/traces/{id}/replay-bundle dereferences MinIO, redacts, and isolates tenants."""
    from agentreplay_replay import ReplayBundleLoader

    client, _, tenant, _ = read_api_env
    now = datetime(2026, 12, 28, 9, 0, 0, tzinfo=UTC)

    large_prompt = {
        "records": [{"idx": i, "content": "Z" * 180} for i in range(150)],
        "authorization": "Bearer leaked-secret-inside-minio",
        "email": "secret.customer@example.com",
    }
    trace_id, _, _, payload = _make_trace_payload(
        project_id=tenant.project_a_id,
        started_at=now,
        status="error",
        large_output=large_prompt,
    )

    ingest_resp = await client.post(
        "/api/v1/traces",
        json=payload,
        headers=_auth(tenant.key_a_full),
    )
    assert ingest_resp.status_code == 201

    bundle_resp = await client.get(
        f"/api/v1/traces/{trace_id}/replay-bundle",
        headers=_auth(tenant.key_a_full),
    )
    assert bundle_resp.status_code == 200
    assert (
        bundle_resp.headers["Content-Disposition"]
        == f'attachment; filename="{trace_id}.agentreplay.json"'
    )
    assert "X-Bundle-SHA256" in bundle_resp.headers

    raw_json = bundle_resp.text
    assert "leaked-secret-inside-minio" not in raw_json
    assert "secret.customer@example.com" not in raw_json

    loaded_bundle = ReplayBundleLoader().load_dict(bundle_resp.json())
    assert loaded_bundle.bundle_sha256 == bundle_resp.headers["X-Bundle-SHA256"]
    assert loaded_bundle.redacted is True
    assert len(loaded_bundle.inline_artifacts) == 1
    assert len(loaded_bundle.dependency_manifest) == 1

    # Write-only key -> 403; cross-tenant key -> 404.
    forbidden = await client.get(
        f"/api/v1/traces/{trace_id}/replay-bundle",
        headers=_auth(tenant.key_a_write_only),
    )
    assert forbidden.status_code == 403

    cross_tenant = await client.get(
        f"/api/v1/traces/{trace_id}/replay-bundle",
        headers=_auth(tenant.key_b_full),
    )
    assert cross_tenant.status_code == 404
