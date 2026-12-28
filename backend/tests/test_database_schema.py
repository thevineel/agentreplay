"""PostgreSQL 16 integration tests for AgentReplay ORM models, constraints, and seeding."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from agentreplay_contracts.models import ExecutionStatus, ReplayMode, SpanKind
from backend.database.models import (
    ApiKey,
    Artifact,
    AuditLog,
    Dataset,
    DatasetExample,
    Event,
    Experiment,
    ExperimentStatus,
    Member,
    MemberRole,
    Organization,
    Project,
    Replay,
    ReplayStatus,
    Score,
    Span,
    Trace,
    User,
)
from backend.database.seed import LOCAL_ORG_SLUG, LOCAL_PROJECT_SLUG, seed_local_dev
from backend.database.session import create_async_db_engine, create_session_maker, get_db_session
from backend.security.api_keys import hash_api_key


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Provide an async session factory bound to the current test event loop."""
    engine = create_async_db_engine()
    factory = create_session_maker(engine)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _cleanup_tenant(
    session_factory: async_sessionmaker[AsyncSession],
    org_id: uuid.UUID | None,
    user_id: uuid.UUID | None = None,
) -> None:
    """Remove test-created Organization/User rows outside failed transactions."""
    async with session_factory() as session, session.begin():
        if org_id is not None:
            org = await session.get(Organization, org_id)
            if org is not None:
                # Replays & Experiments use ON DELETE RESTRICT against traces/datasets;
                # delete them first so Organization CASCADE removes everything else cleanly.
                projects = list(
                    await session.scalars(
                        select(Project.id).where(Project.organization_id == org_id)
                    ),
                )
                if projects:
                    replays = list(
                        await session.scalars(
                            select(Replay).where(Replay.project_id.in_(projects))
                        ),
                    )
                    for replay in replays:
                        await session.delete(replay)
                    experiments = list(
                        await session.scalars(
                            select(Experiment).where(Experiment.project_id.in_(projects)),
                        ),
                    )
                    for experiment in experiments:
                        await session.delete(experiment)
                    await session.flush()
                await session.delete(org)
        if user_id is not None:
            user = await session.get(User, user_id)
            if user is not None:
                await session.delete(user)


async def test_full_tenant_telemetry_replay_eval_chain(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify full org->project->api_key->trace->nested spans->event->artifact->eval chain."""
    suffix = uuid.uuid4().hex[:8]
    org_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    now = datetime.now(UTC)

    try:
        async with session_factory() as session, session.begin():
            org = Organization(name=f"Acme {suffix}", slug=f"acme-{suffix}")
            user = User(email=f"dev-{suffix}@example.com", display_name="Dev User")
            session.add_all([org, user])
            await session.flush()
            org_id = org.id
            user_id = user.id

            member = Member(organization_id=org.id, user_id=user.id, role=MemberRole.OWNER)
            project = Project(
                organization_id=org.id,
                name="Customer Support",
                slug=f"support-{suffix}",
            )
            session.add_all([member, project])
            await session.flush()

            raw_key = f"ar_test_{suffix}"
            api_key = ApiKey(
                project_id=project.id,
                created_by_user_id=user.id,
                name="CI Key",
                key_hash=hash_api_key(raw_key),
                key_prefix=raw_key[:14],
                scopes=["traces:write", "traces:read"],
            )
            session.add(api_key)

            trace_id = uuid.uuid4()
            root_span_id = uuid.uuid4()
            child_llm_id = uuid.uuid4()
            child_tool_id = uuid.uuid4()
            session_id = uuid.uuid4()

            trace = Trace(
                id=trace_id,
                project_id=project.id,
                session_id=session_id,
                status=ExecutionStatus.ERROR,
                started_at=now,
                ended_at=now + timedelta(milliseconds=420),
                root_span_id=root_span_id,
                resource_attributes={"service.name": "support-agent"},
                redaction_summary={"redacted_fields_count": 1, "redacted_patterns_count": 1},
                total_tokens=470,
                estimated_cost_usd=0.000124,
            )
            session.add(trace)
            await session.flush()

            # Insert child tool span BEFORE root span in same transaction to verify
            # deferrable initially-deferred parent_span_id FK handles out-of-order ingestion.
            tool_span = Span(
                id=child_tool_id,
                trace_id=trace.id,
                parent_span_id=root_span_id,
                kind=SpanKind.TOOL,
                name="search_customer",
                status=ExecutionStatus.ERROR,
                started_at=now + timedelta(milliseconds=150),
                ended_at=now + timedelta(milliseconds=400),
                duration_ms=250.0,
                input_payload={"order_id": "123"},
                error={"type": "TimeoutError", "message": "Tool timed out", "retryable": True},
                replay_provenance={"dependency_source": "recorded"},
            )
            llm_span = Span(
                id=child_llm_id,
                trace_id=trace.id,
                parent_span_id=root_span_id,
                kind=SpanKind.LLM,
                name="generate_response",
                status=ExecutionStatus.OK,
                provider="openai",
                model="gpt-4o-mini",
                started_at=now + timedelta(milliseconds=10),
                ended_at=now + timedelta(milliseconds=140),
                duration_ms=130.0,
                usage={"input_tokens": 350, "output_tokens": 120, "total_tokens": 470},
                replay_provenance={"dependency_source": "recorded"},
            )
            root_span = Span(
                id=root_span_id,
                trace_id=trace.id,
                parent_span_id=None,
                kind=SpanKind.AGENT,
                name="customer_support_agent",
                status=ExecutionStatus.ERROR,
                started_at=now,
                ended_at=now + timedelta(milliseconds=420),
                duration_ms=420.0,
                input_payload={"email": "[REDACTED]"},
                replay_provenance={"dependency_source": "recorded"},
            )
            session.add_all([tool_span, llm_span, root_span])
            await session.flush()

            event = Event(
                span_id=tool_span.id,
                event_type="tool.retry_exhausted",
                timestamp=now + timedelta(milliseconds=395),
                payload={"attempt": 3},
            )
            artifact = Artifact(
                project_id=project.id,
                span_id=tool_span.id,
                object_key=f"{project.id}/{trace.id}/{tool_span.id}/output.json",
                content_type="application/json",
                sha256_checksum="a" * 64,
                size_bytes=512,
                redacted=True,
            )
            replay = Replay(
                project_id=project.id,
                source_trace_id=trace.id,
                mode=ReplayMode.HYBRID,
                status=ReplayStatus.COMPLETED,
                config={"mode": "hybrid", "safety_policy": {"allow_live_side_effects": False}},
                summary={"spans_replayed": 3},
                started_at=now,
                ended_at=now + timedelta(milliseconds=50),
            )
            dataset = Dataset(
                project_id=project.id,
                name="support-regressions",
                version=1,
                description="Golden traces",
            )
            session.add_all([event, artifact, replay, dataset])
            await session.flush()

            example = DatasetExample(
                dataset_id=dataset.id,
                source_trace_id=trace.id,
                input={"query": "Where is order 123?"},
                expected_output={"status": "resolved"},
                fixtures={"search_customer": {"order_id": "123"}},
                example_metadata={"severity": "p1"},
            )
            experiment = Experiment(
                project_id=project.id,
                dataset_id=dataset.id,
                name="baseline-v1",
                configuration={"model": "gpt-4o-mini"},
                status=ExperimentStatus.COMPLETED,
                started_at=now,
                ended_at=now + timedelta(seconds=1),
            )
            session.add_all([example, experiment])
            await session.flush()

            score = Score(
                experiment_id=experiment.id,
                example_id=example.id,
                evaluator="exact_match",
                evaluator_version="1.0",
                probabilistic=False,
                score=1.0,
                passed=True,
                rationale="Matched expected fixture output",
            )
            audit = AuditLog(
                organization_id=org.id,
                actor_id=user.id,
                action="api_key.created",
                resource_type="api_key",
                resource_id=str(api_key.id),
                event_metadata={"key_prefix": api_key.key_prefix},
            )
            session.add_all([score, audit])

        async with session_factory() as session:
            loaded_trace = await session.scalar(
                select(Trace)
                .where(Trace.id == trace_id, Trace.project_id == project.id)
                .options(selectinload(Trace.spans).selectinload(Span.events)),
            )
            assert loaded_trace is not None
            assert loaded_trace.status == ExecutionStatus.ERROR
            assert loaded_trace.total_tokens == 470
            assert len(loaded_trace.spans) == 3
            loaded_tool = next(s for s in loaded_trace.spans if s.id == child_tool_id)
            assert loaded_tool.parent_span_id == root_span_id
            assert len(loaded_tool.events) == 1
            assert loaded_tool.events[0].event_type == "tool.retry_exhausted"
    finally:
        await _cleanup_tenant(session_factory, org_id, user_id)


async def test_unique_constraints_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify unique constraints on api_keys.key_hash, datasets, and artifacts."""
    suffix = uuid.uuid4().hex[:8]
    org_id: uuid.UUID | None = None

    try:
        async with session_factory() as session, session.begin():
            org = Organization(name=f"Uniq {suffix}", slug=f"uniq-{suffix}")
            session.add(org)
            await session.flush()
            org_id = org.id

            project = Project(organization_id=org.id, name="Proj", slug="proj")
            session.add(project)
            await session.flush()
            project_id = project.id

            shared_hash = hash_api_key(f"ar_dup_{suffix}")
            session.add(
                ApiKey(
                    project_id=project_id,
                    name="Key 1",
                    key_hash=shared_hash,
                    key_prefix="ar_dup_1",
                    scopes=["traces:read"],
                ),
            )
            session.add(
                Dataset(project_id=project_id, name="ds-eval", version=1),
            )
            trace = Trace(
                project_id=project_id,
                status=ExecutionStatus.OK,
                started_at=datetime.now(UTC),
                root_span_id=uuid.uuid4(),
            )
            session.add(trace)
            await session.flush()
            trace_id = trace.id

            span = Span(
                trace_id=trace_id,
                kind=SpanKind.AGENT,
                name="root",
                status=ExecutionStatus.OK,
                started_at=datetime.now(UTC),
            )
            session.add(span)
            await session.flush()
            span_id = span.id

            session.add(
                Artifact(
                    project_id=project_id,
                    span_id=span_id,
                    object_key="same/object.json",
                    content_type="application/json",
                    sha256_checksum="b" * 64,
                    size_bytes=10,
                    redacted=True,
                ),
            )

        with pytest.raises(IntegrityError):
            async with session_factory() as session, session.begin():
                session.add(
                    ApiKey(
                        project_id=project_id,
                        name="Key 2",
                        key_hash=shared_hash,
                        key_prefix="ar_dup_2",
                        scopes=["traces:read"],
                    ),
                )

        with pytest.raises(IntegrityError):
            async with session_factory() as session, session.begin():
                session.add(Dataset(project_id=project_id, name="ds-eval", version=1))

        # Version 2 for the same dataset name is allowed.
        async with session_factory() as session, session.begin():
            session.add(Dataset(project_id=project_id, name="ds-eval", version=2))

        with pytest.raises(IntegrityError):
            async with session_factory() as session, session.begin():
                session.add(
                    Artifact(
                        project_id=project_id,
                        span_id=span_id,
                        object_key="same/object.json",
                        content_type="application/json",
                        sha256_checksum="c" * 64,
                        size_bytes=12,
                        redacted=True,
                    ),
                )
    finally:
        await _cleanup_tenant(session_factory, org_id)


async def test_foreign_key_cascade_and_restrict_policies(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify RESTRICT protects audit-linked traces/datasets while CASCADE cleans org subtrees."""
    suffix = uuid.uuid4().hex[:8]
    org_id: uuid.UUID | None = None

    try:
        async with session_factory() as session, session.begin():
            org = Organization(name=f"FK {suffix}", slug=f"fk-{suffix}")
            session.add(org)
            await session.flush()
            org_id = org.id

            project = Project(organization_id=org.id, name="FK Proj", slug="fk-proj")
            session.add(project)
            await session.flush()
            project_id = project.id

            trace = Trace(
                project_id=project_id,
                status=ExecutionStatus.OK,
                started_at=datetime.now(UTC),
                root_span_id=uuid.uuid4(),
            )
            dataset = Dataset(project_id=project_id, name="fk-ds", version=1)
            session.add_all([trace, dataset])
            await session.flush()
            trace_id = trace.id
            dataset_id = dataset.id

            span = Span(
                trace_id=trace_id,
                kind=SpanKind.AGENT,
                name="root",
                status=ExecutionStatus.OK,
                started_at=datetime.now(UTC),
            )
            session.add(span)
            await session.flush()

            replay = Replay(
                project_id=project_id,
                source_trace_id=trace_id,
                mode=ReplayMode.RECORDED,
                status=ReplayStatus.PENDING,
            )
            experiment = Experiment(
                project_id=project_id,
                dataset_id=dataset_id,
                name="exp",
                status=ExperimentStatus.PENDING,
            )
            session.add_all([replay, experiment])
            await session.flush()
            replay_id = replay.id
            experiment_id = experiment.id

        # RESTRICT prevents deleting trace referenced by replay.source_trace_id.
        with pytest.raises(IntegrityError):
            async with session_factory() as session, session.begin():
                t = await session.get(Trace, trace_id)
                assert t is not None
                await session.delete(t)

        # RESTRICT prevents deleting dataset referenced by experiment.dataset_id.
        with pytest.raises(IntegrityError):
            async with session_factory() as session, session.begin():
                d = await session.get(Dataset, dataset_id)
                assert d is not None
                await session.delete(d)

        # Delete Replay and Experiment, then delete Organization -> CASCADE wipes subtree.
        async with session_factory() as session, session.begin():
            r = await session.get(Replay, replay_id)
            e = await session.get(Experiment, experiment_id)
            assert r is not None and e is not None
            await session.delete(r)
            await session.delete(e)
            await session.flush()

            o = await session.get(Organization, org_id)
            assert o is not None
            await session.delete(o)

        org_id = None
        async with session_factory() as session:
            assert (
                await session.scalar(select(func.count(Project.id)).where(Project.id == project_id))
                == 0
            )
            assert (
                await session.scalar(select(func.count(Trace.id)).where(Trace.id == trace_id)) == 0
            )
            assert (
                await session.scalar(select(func.count(Span.id)).where(Span.trace_id == trace_id))
                == 0
            )
    finally:
        await _cleanup_tenant(session_factory, org_id)


async def test_seed_local_dev_idempotent_and_session_dependency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify seed_local_dev() is idempotent and get_db_session() yields a live session."""
    async with session_factory() as session, session.begin():
        first = await seed_local_dev(session)

    async with session_factory() as session, session.begin():
        second = await seed_local_dev(session)

    assert second.organization_id == first.organization_id
    assert second.project_id == first.project_id
    assert second.created_org is False
    assert second.created_project is False
    assert second.created_api_key is False
    assert second.raw_api_key is None

    async with session_factory() as session:
        org_count = await session.scalar(
            select(func.count(Organization.id)).where(Organization.slug == LOCAL_ORG_SLUG),
        )
        proj_count = await session.scalar(
            select(func.count(Project.id)).where(
                Project.organization_id == first.organization_id,
                Project.slug == LOCAL_PROJECT_SLUG,
            ),
        )
        key_count = await session.scalar(
            select(func.count(ApiKey.id)).where(ApiKey.project_id == first.project_id),
        )
        assert org_count == 1
        assert proj_count == 1
        assert key_count == 1

    # Verify FastAPI-compatible get_db_session() generator yields an active AsyncSession.
    async with contextlib.aclosing(get_db_session()) as gen:  # type: ignore[type-var]
        session = await anext(gen)
        ping = await session.scalar(text("SELECT 1"))
        assert ping == 1
