"""Integration tests for FastAPI ingestion, API-key auth, tenant isolation, Redis idempotency, and OTLP."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentreplay_api.dependencies.idempotency import RedisIdempotencyManager
from agentreplay_api.main import create_app
from agentreplay_contracts.models import ExecutionStatus, SpanKind
from backend.database.models import ApiKey, Event, Organization, Project, Span, Trace
from backend.security.api_keys import hash_api_key


@dataclass(frozen=True)
class TenantFixture:
    """Test organization, two projects, and scoped/invalid API keys."""

    org_id: uuid.UUID
    project_a_id: uuid.UUID
    project_b_id: uuid.UUID
    key_a_write: str
    key_a_write_id: uuid.UUID
    key_a_read_only: str
    key_a_revoked: str
    key_a_expired: str
    key_b_write: str


type ApiEnv = tuple[
    httpx.AsyncClient,
    async_sessionmaker[AsyncSession],
    TenantFixture,
    list[str],
    Redis,
]


@pytest.fixture
async def api_env() -> AsyncIterator[ApiEnv]:
    """Boot FastAPI app lifespan, create isolated test tenants/keys, and clean up afterwards."""
    app = create_app()
    redis_keys_to_clean: list[str] = []
    suffix = uuid.uuid4().hex[:8]

    async with app.router.lifespan_context(app):
        await app.state.artifact_store.ensure_bucket_exists()
        session_maker: async_sessionmaker[AsyncSession] = app.state.session_maker

        async with session_maker() as session, session.begin():
            org = Organization(name=f"API Org {suffix}", slug=f"api-org-{suffix}")
            session.add(org)
            await session.flush()

            proj_a = Project(organization_id=org.id, name="Proj A", slug=f"proj-a-{suffix}")
            proj_b = Project(organization_id=org.id, name="Proj B", slug=f"proj-b-{suffix}")
            session.add_all([proj_a, proj_b])
            await session.flush()

            raw_a_write = f"ar_test_aw_{uuid.uuid4().hex}"
            raw_a_read = f"ar_test_ar_{uuid.uuid4().hex}"
            raw_a_revoked = f"ar_test_arev_{uuid.uuid4().hex}"
            raw_a_expired = f"ar_test_aexp_{uuid.uuid4().hex}"
            raw_b_write = f"ar_test_bw_{uuid.uuid4().hex}"

            now = datetime.now(UTC)
            key_aw = ApiKey(
                project_id=proj_a.id,
                name="Proj A Write",
                key_hash=hash_api_key(raw_a_write),
                key_prefix=raw_a_write[:16],
                scopes=["traces:write", "traces:read"],
            )
            key_ar = ApiKey(
                project_id=proj_a.id,
                name="Proj A Read Only",
                key_hash=hash_api_key(raw_a_read),
                key_prefix=raw_a_read[:16],
                scopes=["traces:read"],
            )
            key_arev = ApiKey(
                project_id=proj_a.id,
                name="Proj A Revoked",
                key_hash=hash_api_key(raw_a_revoked),
                key_prefix=raw_a_revoked[:16],
                scopes=["traces:write"],
                revoked_at=now - timedelta(minutes=5),
            )
            key_aexp = ApiKey(
                project_id=proj_a.id,
                name="Proj A Expired",
                key_hash=hash_api_key(raw_a_expired),
                key_prefix=raw_a_expired[:16],
                scopes=["traces:write"],
                expires_at=now - timedelta(minutes=5),
            )
            key_bw = ApiKey(
                project_id=proj_b.id,
                name="Proj B Write",
                key_hash=hash_api_key(raw_b_write),
                key_prefix=raw_b_write[:16],
                scopes=["traces:write"],
            )
            session.add_all([key_aw, key_ar, key_arev, key_aexp, key_bw])
            await session.flush()

            tenant = TenantFixture(
                org_id=org.id,
                project_a_id=proj_a.id,
                project_b_id=proj_b.id,
                key_a_write=raw_a_write,
                key_a_write_id=key_aw.id,
                key_a_read_only=raw_a_read,
                key_a_revoked=raw_a_revoked,
                key_a_expired=raw_a_expired,
                key_b_write=raw_b_write,
            )

        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            try:
                yield client, session_maker, tenant, redis_keys_to_clean, app.state.redis
            finally:
                if redis_keys_to_clean:
                    await app.state.redis.delete(*redis_keys_to_clean)
                async with session_maker() as cleanup_session, cleanup_session.begin():
                    org_row = await cleanup_session.get(Organization, tenant.org_id)
                    if org_row is not None:
                        await cleanup_session.delete(org_row)


def _auth_header(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _build_contract_trace(
    *,
    project_id: uuid.UUID,
    trace_id: uuid.UUID | None = None,
    root_span_id: uuid.UUID | None = None,
    llm_span_id: uuid.UUID | None = None,
    include_error_span: bool = False,
) -> dict[str, object]:
    tid = str(trace_id or uuid.uuid4())
    root_sid = str(root_span_id or uuid.uuid4())
    llm_sid = str(llm_span_id or uuid.uuid4())
    event_id = str(uuid.uuid4())

    spans: list[dict[str, object]] = [
        {
            "span_id": root_sid,
            "trace_id": tid,
            "parent_span_id": None,
            "kind": "agent",
            "name": "customer_support_agent",
            "status": "ok",
            "started_at": "2026-12-27T10:00:00.000Z",
            "ended_at": "2026-12-27T10:00:01.200Z",
            "duration_ms": 1200.0,
            "attributes": {"openinference.span.kind": "AGENT"},
            "provider": None,
            "model": None,
            "usage": None,
            "input": {"query": "Where is order 123?"},
            "output": {"status": "answered"},
            "error": None,
            "events": [],
            "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
        },
        {
            "span_id": llm_sid,
            "trace_id": tid,
            "parent_span_id": root_sid,
            "kind": "llm",
            "name": "generate_response",
            "status": "ok",
            "started_at": "2026-12-27T10:00:00.100Z",
            "ended_at": "2026-12-27T10:00:00.900Z",
            "duration_ms": 800.0,
            "attributes": {
                "openinference.span.kind": "LLM",
                "llm.provider": "openai",
                "llm.model_name": "gpt-4o-mini",
            },
            "provider": "openai",
            "model": "gpt-4o-mini",
            "usage": {
                "input_tokens": 300,
                "output_tokens": 100,
                "total_tokens": 400,
                "estimated_cost_usd": 0.0002,
            },
            "input": {"messages": [{"role": "user", "content": "Hello"}]},
            "output": {"role": "assistant", "content": "Checking order 123."},
            "error": None,
            "events": [
                {
                    "event_id": event_id,
                    "span_id": llm_sid,
                    "event_type": "llm.completed",
                    "timestamp": "2026-12-27T10:00:00.895Z",
                    "payload": {"finish_reason": "stop"},
                }
            ],
            "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
        },
    ]

    if include_error_span:
        tool_sid = str(uuid.uuid4())
        spans.append(
            {
                "span_id": tool_sid,
                "trace_id": tid,
                "parent_span_id": root_sid,
                "kind": "tool",
                "name": "search_customer",
                "status": "error",
                "started_at": "2026-12-27T10:00:00.950Z",
                "ended_at": "2026-12-27T10:00:01.190Z",
                "duration_ms": 240.0,
                "attributes": {"openinference.span.kind": "TOOL", "tool.name": "search_customer"},
                "provider": "crm",
                "model": None,
                "usage": None,
                "input": {"order_id": "123"},
                "output": None,
                "error": {
                    "type": "TimeoutError",
                    "message": "CRM timed out",
                    "stacktrace": None,
                    "retryable": True,
                },
                "events": [],
                "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
            }
        )

    return {
        "schema_version": "1.0",
        "trace_id": tid,
        "project_id": str(project_id),
        "session_id": None,
        "status": "ok",
        "started_at": "2026-12-27T10:00:00.000Z",
        "ended_at": "2026-12-27T10:00:01.200Z",
        "root_span_id": root_sid,
        "spans": spans,
        "resource_attributes": {"service.name": "support-agent"},
        "redaction_summary": {
            "redacted": True,
            "fields_redacted": 0,
            "rules_applied": [],
            "strategy": "redactor_v1",
        },
    }


async def test_health_ready_and_openapi(api_env: ApiEnv) -> None:
    """Verify /health, /ready (Postgres + Redis), and /openapi.json render cleanly."""
    client, _, _, _, _ = api_env

    health_resp = await client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"
    assert "X-Request-ID" in health_resp.headers

    ready_resp = await client.get("/ready")
    assert ready_resp.status_code == 200
    assert ready_resp.json() == {
        "status": "ready",
        "checks": {"postgres": "ok", "redis": "ok", "s3": "ok"},
    }

    openapi_resp = await client.get("/openapi.json")
    assert openapi_resp.status_code == 200
    paths = openapi_resp.json()["paths"]
    for expected_path in (
        "/api/v1/traces",
        "/api/v1/traces/{trace_id}",
        "/api/v1/traces/{trace_id}/spans",
        "/api/v1/traces/{trace_id}/events",
        "/api/v1/traces/{trace_id}/artifacts",
        "/api/v1/traces/{trace_id}/artifacts/{artifact_id}",
        "/api/v1/traces/batch",
        "/api/v1/spans",
        "/api/v1/events",
        "/api/v1/otlp/v1/traces",
    ):
        assert expected_path in paths


async def test_ingest_trace_spans_and_events_with_rollups(api_env: ApiEnv) -> None:
    """Verify /traces, /spans, and /events persist rows, roll up metrics, and update last_used_at."""
    client, session_maker, tenant, _, _ = api_env
    trace_id = uuid.uuid4()
    root_span_id = uuid.uuid4()
    llm_span_id = uuid.uuid4()

    trace_payload = _build_contract_trace(
        project_id=tenant.project_a_id,
        trace_id=trace_id,
        root_span_id=root_span_id,
        llm_span_id=llm_span_id,
        include_error_span=False,
    )
    resp = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers=_auth_header(tenant.key_a_write),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "accepted"
    assert body["trace"]["trace_id"] == str(trace_id)
    assert body["trace"]["spans_count"] == 2
    assert body["trace"]["events_count"] == 1
    assert body["trace"]["total_tokens"] == 400
    assert body["trace"]["estimated_cost_usd"] == pytest.approx(0.0002)

    # Submitting the exact same trace ID without Idempotency-Key yields 409 Conflict (never 500).
    dup_resp = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers=_auth_header(tenant.key_a_write),
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["error"]["code"] == "duplicate_resource"

    # Append a child span that fails with token usage -> verify trace error & token rollup.
    extra_span_id = uuid.uuid4()
    spans_resp = await client.post(
        "/api/v1/spans",
        json={
            "schema_version": "1.0",
            "spans": [
                {
                    "span_id": str(extra_span_id),
                    "trace_id": str(trace_id),
                    "parent_span_id": str(root_span_id),
                    "kind": "tool",
                    "name": "refund_lookup",
                    "status": "error",
                    "started_at": "2026-12-27T10:00:01.300Z",
                    "ended_at": "2026-12-27T10:00:01.800Z",
                    "duration_ms": 500.0,
                    "attributes": {"tool.name": "refund_lookup"},
                    "provider": "billing",
                    "model": None,
                    "usage": {
                        "input_tokens": 50,
                        "output_tokens": 10,
                        "total_tokens": 60,
                        "estimated_cost_usd": 0.0001,
                    },
                    "input": {"order_id": "123"},
                    "output": None,
                    "error": {
                        "type": "TimeoutError",
                        "message": "Billing timeout",
                        "stacktrace": None,
                        "retryable": True,
                    },
                    "events": [],
                    "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
                }
            ],
        },
        headers=_auth_header(tenant.key_a_write),
    )
    assert spans_resp.status_code == 201
    assert spans_resp.json()["spans_ingested"] == 1

    # Append standalone event to llm_span_id.
    evt_id = uuid.uuid4()
    events_resp = await client.post(
        "/api/v1/events",
        json={
            "schema_version": "1.0",
            "events": [
                {
                    "event_id": str(evt_id),
                    "span_id": str(llm_span_id),
                    "event_type": "guardrail.passed",
                    "timestamp": "2026-12-27T10:00:01.900Z",
                    "payload": {"policy": "pii-safe"},
                }
            ],
        },
        headers=_auth_header(tenant.key_a_write),
    )
    assert events_resp.status_code == 201
    assert events_resp.json()["events_ingested"] == 1

    async with session_maker() as session:
        trace_row = await session.get(Trace, trace_id)
        assert trace_row is not None
        assert trace_row.project_id == tenant.project_a_id
        assert trace_row.status == ExecutionStatus.ERROR
        assert trace_row.total_tokens == 460
        assert trace_row.estimated_cost_usd == pytest.approx(0.0003)

        span_count = await session.scalar(
            select(func.count(Span.id)).where(Span.trace_id == trace_id)
        )
        assert span_count == 3

        event_row = await session.get(Event, evt_id)
        assert event_row is not None
        assert event_row.event_type == "guardrail.passed"

        key_row = await session.get(ApiKey, tenant.key_a_write_id)
        assert key_row is not None
        assert key_row.last_used_at is not None


async def test_batch_ingestion_and_redis_idempotency(api_env: ApiEnv) -> None:
    """Verify /traces/batch deduplication, payload mismatch 409, and in-flight lock conflict."""
    client, session_maker, tenant, redis_keys, redis_client = api_env
    trace_1 = _build_contract_trace(project_id=tenant.project_a_id, include_error_span=True)
    trace_2 = _build_contract_trace(project_id=tenant.project_a_id, include_error_span=False)
    batch_payload = {"schema_version": "1.0", "traces": [trace_1, trace_2]}

    idem_key = f"batch-{uuid.uuid4()}"
    redis_key = RedisIdempotencyManager.build_key(
        project_id=tenant.project_a_id,
        method="POST",
        path="/api/v1/traces/batch",
        idempotency_key=idem_key,
    )
    redis_keys.append(redis_key)

    headers = {**_auth_header(tenant.key_a_write), "Idempotency-Key": idem_key}

    first = await client.post("/api/v1/traces/batch", json=batch_payload, headers=headers)
    assert first.status_code == 202
    assert first.headers["Idempotency-Replayed"] == "false"
    assert first.json()["traces_ingested"] == 2
    assert first.json()["spans_ingested"] == 5

    # Exact duplicate retry replays cached 202 response without creating duplicate DB rows.
    second = await client.post("/api/v1/traces/batch", json=batch_payload, headers=headers)
    assert second.status_code == 202
    assert second.headers["Idempotency-Replayed"] == "true"
    assert second.json() == first.json()

    # Reusing the same Idempotency-Key with a different payload must return 409 Conflict.
    other_payload = {
        "schema_version": "1.0",
        "traces": [_build_contract_trace(project_id=tenant.project_a_id)],
    }
    mismatch = await client.post("/api/v1/traces/batch", json=other_payload, headers=headers)
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "idempotency_payload_mismatch"

    # Simulate an active in-flight lock for a new key -> returns 409 idempotency_conflict.
    inflight_key = f"inflight-{uuid.uuid4()}"
    inflight_redis_key = RedisIdempotencyManager.build_key(
        project_id=tenant.project_a_id,
        method="POST",
        path="/api/v1/traces/batch",
        idempotency_key=inflight_key,
    )
    redis_keys.append(inflight_redis_key)
    await redis_client.set(
        inflight_redis_key,
        json.dumps({"state": "in_flight", "token": "busy", "request_hash": "abc"}),
        ex=30,
    )
    inflight_resp = await client.post(
        "/api/v1/traces/batch",
        json=batch_payload,
        headers={**_auth_header(tenant.key_a_write), "Idempotency-Key": inflight_key},
    )
    assert inflight_resp.status_code == 409
    assert inflight_resp.json()["error"]["code"] == "idempotency_conflict"

    async with session_maker() as session:
        count = await session.scalar(
            select(func.count(Trace.id)).where(Trace.project_id == tenant.project_a_id),
        )
        assert count == 2


async def test_otlp_openinference_translation_and_persistence(api_env: ApiEnv) -> None:
    """Verify POST /api/v1/otlp/v1/traces translates OpenInference attributes losslessly."""
    client, session_maker, tenant, redis_keys, _ = api_env
    otel_trace_hex = uuid.uuid4().hex
    root_span_hex = uuid.uuid4().hex[:16]
    llm_span_hex = uuid.uuid4().hex[:16]
    tool_span_hex = uuid.uuid4().hex[:16]

    otlp_payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "otlp-support-agent"}},
                        {"key": "deployment.environment", "value": {"stringValue": "local"}},
                        {"key": "session.id", "value": {"stringValue": "sess-otlp-001"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": "openinference.instrumentation.openai",
                            "version": "0.1.0",
                        },
                        "spans": [
                            {
                                "traceId": otel_trace_hex,
                                "spanId": root_span_hex,
                                "parentSpanId": "",
                                "name": "support_workflow",
                                "startTimeUnixNano": "1766829600000000000",
                                "endTimeUnixNano": "1766829602000000000",
                                "attributes": [
                                    {
                                        "key": "openinference.span.kind",
                                        "value": {"stringValue": "AGENT"},
                                    },
                                    {
                                        "key": "input.value",
                                        "value": {"stringValue": "Refund please"},
                                    },
                                ],
                                "status": {"code": 2, "message": "Downstream tool failed"},
                            },
                            {
                                "traceId": otel_trace_hex,
                                "spanId": llm_span_hex,
                                "parentSpanId": root_span_hex,
                                "name": "chat_completion",
                                "startTimeUnixNano": "1766829600100000000",
                                "endTimeUnixNano": "1766829601000000000",
                                "attributes": [
                                    {
                                        "key": "openinference.span.kind",
                                        "value": {"stringValue": "LLM"},
                                    },
                                    {"key": "llm.provider", "value": {"stringValue": "openai"}},
                                    {
                                        "key": "llm.model_name",
                                        "value": {"stringValue": "gpt-4o-mini"},
                                    },
                                    {"key": "llm.token_count.prompt", "value": {"intValue": "250"}},
                                    {
                                        "key": "llm.token_count.completion",
                                        "value": {"intValue": "75"},
                                    },
                                    {"key": "llm.cost.total", "value": {"doubleValue": 0.00018}},
                                    {
                                        "key": "input.mime_type",
                                        "value": {"stringValue": "application/json"},
                                    },
                                    {
                                        "key": "input.value",
                                        "value": {"stringValue": '{"prompt":"check refund"}'},
                                    },
                                ],
                                "status": {"code": 1},
                            },
                            {
                                "traceId": otel_trace_hex,
                                "spanId": tool_span_hex,
                                "parentSpanId": root_span_hex,
                                "name": "crm_lookup",
                                "startTimeUnixNano": "1766829601100000000",
                                "endTimeUnixNano": "1766829601900000000",
                                "attributes": [
                                    {
                                        "key": "openinference.span.kind",
                                        "value": {"stringValue": "TOOL"},
                                    },
                                    {"key": "tool.name", "value": {"stringValue": "crm_lookup"}},
                                    {
                                        "key": "agentreplay.error.retryable",
                                        "value": {"boolValue": True},
                                    },
                                ],
                                "events": [
                                    {
                                        "timeUnixNano": "1766829601890000000",
                                        "name": "exception",
                                        "attributes": [
                                            {
                                                "key": "exception.type",
                                                "value": {"stringValue": "TimeoutError"},
                                            },
                                            {
                                                "key": "exception.message",
                                                "value": {"stringValue": "CRM gateway timeout"},
                                            },
                                        ],
                                    }
                                ],
                                "status": {"code": 2, "message": "Timeout"},
                            },
                        ],
                    }
                ],
            }
        ]
    }

    idem_key = f"otlp-{uuid.uuid4()}"
    redis_keys.append(
        RedisIdempotencyManager.build_key(
            project_id=tenant.project_a_id,
            method="POST",
            path="/api/v1/otlp/v1/traces",
            idempotency_key=idem_key,
        )
    )
    resp = await client.post(
        "/api/v1/otlp/v1/traces",
        json=otlp_payload,
        headers={**_auth_header(tenant.key_a_write), "Idempotency-Key": idem_key},
    )
    assert resp.status_code == 202
    data = resp.json()
    assert data["traces_ingested"] == 1
    assert data["spans_ingested"] == 3
    assert data["events_ingested"] == 1

    ingested_trace_id = uuid.UUID(data["traces"][0]["trace_id"])
    assert data["traces"][0]["total_tokens"] == 325
    assert data["traces"][0]["estimated_cost_usd"] == pytest.approx(0.00018)
    assert data["traces"][0]["status"] == "error"

    async with session_maker() as session:
        spans = list(
            await session.scalars(select(Span).where(Span.trace_id == ingested_trace_id)),
        )
        assert len(spans) == 3
        llm_span = next(s for s in spans if s.kind == SpanKind.LLM)
        assert llm_span.provider == "openai"
        assert llm_span.model == "gpt-4o-mini"
        assert llm_span.input_payload == {"prompt": "check refund"}
        assert llm_span.usage is not None
        assert llm_span.usage["total_tokens"] == 325

        tool_span = next(s for s in spans if s.kind == SpanKind.TOOL)
        assert tool_span.error is not None
        assert tool_span.error["type"] == "TimeoutError"
        assert tool_span.error["message"] == "CRM gateway timeout"
        assert tool_span.error["retryable"] is True


async def test_authentication_scopes_and_cross_tenant_isolation(api_env: ApiEnv) -> None:
    """Verify 401/403 key guards, 403/404 cross-tenant barriers, and 422 error envelopes."""
    client, _, tenant, redis_keys, _ = api_env
    trace_id = uuid.uuid4()
    root_span_id = uuid.uuid4()
    llm_span_id = uuid.uuid4()
    trace_payload = _build_contract_trace(
        project_id=tenant.project_a_id,
        trace_id=trace_id,
        root_span_id=root_span_id,
        llm_span_id=llm_span_id,
    )

    # 1. Auth failures -> 401 standardized error envelope.
    for headers in (
        {},
        {"Authorization": "Basic abc123"},
        {"Authorization": "Bearer ar_nonexistent_secret_key"},
        _auth_header(tenant.key_a_revoked),
        _auth_header(tenant.key_a_expired),
    ):
        r = await client.post("/api/v1/traces", json=trace_payload, headers=headers)
        assert r.status_code == 401
        err = r.json()["error"]
        assert set(err.keys()) >= {"code", "message", "request_id"}
        assert "ar_" not in err["message"]

    # 2. Scope failure (traces:read lacks traces:write) -> 403 insufficient_scope.
    scope_resp = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers=_auth_header(tenant.key_a_read_only),
    )
    assert scope_resp.status_code == 403
    assert scope_resp.json()["error"]["code"] == "insufficient_scope"

    # 3. Cross-tenant trace injection (Project B key posting Project A trace) -> 403 tenant_mismatch.
    cross_trace = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers=_auth_header(tenant.key_b_write),
    )
    assert cross_trace.status_code == 403
    assert cross_trace.json()["error"]["code"] == "tenant_mismatch"

    # Cross-tenant OTLP declaration -> 403 tenant_mismatch.
    cross_otlp = await client.post(
        "/api/v1/otlp/v1/traces",
        json={
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "agentreplay.project_id",
                                "value": {"stringValue": str(tenant.project_a_id)},
                            }
                        ]
                    },
                    "scopeSpans": [],
                }
            ]
        },
        headers=_auth_header(tenant.key_b_write),
    )
    assert cross_otlp.status_code == 403
    assert cross_otlp.json()["error"]["code"] == "tenant_mismatch"

    # Seed Project A's trace validly first, then attempt cross-tenant span/event append from Project B.
    created = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers=_auth_header(tenant.key_a_write),
    )
    assert created.status_code == 201

    cross_span = await client.post(
        "/api/v1/spans",
        json={
            "schema_version": "1.0",
            "spans": [
                {
                    "span_id": str(uuid.uuid4()),
                    "trace_id": str(trace_id),
                    "parent_span_id": str(root_span_id),
                    "kind": "tool",
                    "name": "hijack",
                    "status": "ok",
                    "started_at": "2026-12-27T10:00:02.000Z",
                    "ended_at": "2026-12-27T10:00:02.100Z",
                    "duration_ms": 100.0,
                    "attributes": {},
                    "provider": None,
                    "model": None,
                    "usage": None,
                    "input": None,
                    "output": None,
                    "error": None,
                    "events": [],
                    "replay_provenance": {"dependency_source": "recorded", "source_span_id": None},
                }
            ],
        },
        headers=_auth_header(tenant.key_b_write),
    )
    assert cross_span.status_code == 404
    assert cross_span.json()["error"]["code"] == "trace_not_found"

    cross_event = await client.post(
        "/api/v1/events",
        json={
            "schema_version": "1.0",
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "span_id": str(llm_span_id),
                    "event_type": "hijack.event",
                    "timestamp": "2026-12-27T10:00:02.100Z",
                    "payload": None,
                }
            ],
        },
        headers=_auth_header(tenant.key_b_write),
    )
    assert cross_event.status_code == 404
    assert cross_event.json()["error"]["code"] == "span_not_found"

    # 4. Malformed contract payload -> standardized 422 validation_error envelope.
    # Also verify a failed request with an Idempotency-Key releases its lock rather than wedging retries.
    bad_resp = await client.post(
        "/api/v1/traces",
        json={"schema_version": "9.9", "trace_id": "not-a-uuid"},
        headers=_auth_header(tenant.key_a_write),
    )
    assert bad_resp.status_code == 422
    bad_err = bad_resp.json()["error"]
    assert bad_err["code"] == "validation_error"
    assert isinstance(bad_err["details"], list)
    assert bad_err["request_id"]

    # Empty Idempotency-Key -> 422 invalid_idempotency_key.
    bad_idem = await client.post(
        "/api/v1/traces",
        json=trace_payload,
        headers={**_auth_header(tenant.key_a_write), "Idempotency-Key": "   "},
    )
    assert bad_idem.status_code == 422
    assert bad_idem.json()["error"]["code"] == "invalid_idempotency_key"

    # Empty OTLP spans with Idempotency-Key releases lock cleanly so subsequent retry works.
    retry_key = f"retry-{uuid.uuid4()}"
    redis_keys.append(
        RedisIdempotencyManager.build_key(
            project_id=tenant.project_a_id,
            method="POST",
            path="/api/v1/otlp/v1/traces",
            idempotency_key=retry_key,
        )
    )
    empty_otlp = await client.post(
        "/api/v1/otlp/v1/traces",
        json={"resourceSpans": []},
        headers={**_auth_header(tenant.key_a_write), "Idempotency-Key": retry_key},
    )
    assert empty_otlp.status_code == 422
    assert empty_otlp.json()["error"]["code"] == "invalid_otlp_payload"

    valid_otlp_retry = await client.post(
        "/api/v1/otlp/v1/traces",
        json={
            "resourceSpans": [
                {
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": hashlib.sha256(b"retry").hexdigest()[:32],
                                    "spanId": "1111222233334444",
                                    "name": "retry_root",
                                    "startTimeUnixNano": "1766829600000000000",
                                    "endTimeUnixNano": "1766829600100000000",
                                    "status": {"code": 1},
                                }
                            ]
                        }
                    ]
                }
            ]
        },
        headers={**_auth_header(tenant.key_a_write), "Idempotency-Key": retry_key},
    )
    assert valid_otlp_retry.status_code == 202
