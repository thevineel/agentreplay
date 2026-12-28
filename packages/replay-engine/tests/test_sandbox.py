"""Tests for ReplaySafetyGuard, BudgetGuard, source immutability, and FixtureStore."""

from __future__ import annotations

import pytest

from agentreplay_contracts.models import (
    ArtifactRef,
    DependencySource,
    ExecutionStatus,
    RedactionSummary,
    ReplayConfig,
    ReplayMode,
    ReplayProvenance,
    SafetyPolicy,
    Span,
    SpanKind,
    SpanOverride,
    Trace,
)
from agentreplay_replay import (
    BudgetGuard,
    FixtureStore,
    LiveExecutionDeniedError,
    ReplayBudgetExceededError,
    ReplayBundleExporter,
    ReplaySafetyGuard,
    UnsafeSideEffectError,
    assert_source_trace_immutable,
    canonical_sha256,
    create_replay_run_identity,
    detect_high_risk_tool_tags,
)

TRACE_ID = "01940f2a-3333-7000-8000-000000000003"
PROJECT_ID = "01940f2a-1111-7000-8000-000000000001"
ROOT_SPAN_ID = "01940f2a-4444-7000-8000-000000000010"
LLM_SPAN_ID = "01940f2a-4444-7000-8000-000000000020"
TOOL_SPAN_ID = "01940f2a-4444-7000-8000-000000000030"
ARTIFACT_ID = "550e8400-e29b-41d4-a716-446655440001"


def _make_sample_trace() -> tuple[Trace, dict[str, object]]:
    art_payload = {"prompt": "Summarize billing dispute #42"}
    ref = ArtifactRef(
        artifact_id=ARTIFACT_ID,
        object_key=f"tenants/{PROJECT_ID}/{ARTIFACT_ID}.json",
        content_type="application/json",
        sha256_checksum="0" * 64,
        size_bytes=64,
        redacted=True,
    )
    trace = Trace(
        trace_id=TRACE_ID,
        project_id=PROJECT_ID,
        session_id=None,
        status=ExecutionStatus.OK,
        started_at="2026-12-28T10:00:00.000Z",
        ended_at="2026-12-28T10:00:01.000Z",
        root_span_id=ROOT_SPAN_ID,
        resource_attributes={"service.name": "billing-agent"},
        redaction_summary=RedactionSummary(
            redacted=True,
            fields_redacted=0,
            rules_applied=(),
            strategy="sdk_redaction_v1",
        ),
        spans=(
            Span(
                span_id=ROOT_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=None,
                kind=SpanKind.AGENT,
                name="billing_agent",
                status=ExecutionStatus.OK,
                started_at="2026-12-28T10:00:00.000Z",
                ended_at="2026-12-28T10:00:01.000Z",
                duration_ms=1000.0,
                attributes={},
                provider=None,
                model=None,
                usage=None,
                input={"order_id": "ORD-42"},
                output={"done": True},
                error=None,
                events=(),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
            Span(
                span_id=LLM_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=ROOT_SPAN_ID,
                kind=SpanKind.LLM,
                name="generate_response",
                status=ExecutionStatus.OK,
                started_at="2026-12-28T10:00:00.100Z",
                ended_at="2026-12-28T10:00:00.400Z",
                duration_ms=300.0,
                attributes={},
                provider="openai",
                model="gpt-4o-mini",
                usage=None,
                input=ref,
                output={"decision": "lookup"},
                error=None,
                events=(),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
            Span(
                span_id=TOOL_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=ROOT_SPAN_ID,
                kind=SpanKind.TOOL,
                name="search_customer",
                status=ExecutionStatus.OK,
                started_at="2026-12-28T10:00:00.450Z",
                ended_at="2026-12-28T10:00:00.950Z",
                duration_ms=500.0,
                attributes={},
                provider="crm",
                model=None,
                usage=None,
                input={"customer_id": "C-1"},
                output={"tier": "enterprise"},
                error=None,
                events=(),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
        ),
    )
    return trace, {ARTIFACT_ID: art_payload}


def test_default_mode_a_allows_recorded_and_mocked_but_blocks_live() -> None:
    """Default Mode A (recorded) denies every live dependency request."""
    guard = ReplaySafetyGuard()

    recorded = guard.authorize_span_execution(
        "search_customer", SpanKind.TOOL, DependencySource.RECORDED
    )
    assert recorded.allowed_mode == DependencySource.RECORDED

    mocked = guard.authorize_span_execution(
        "charge_card", SpanKind.TOOL, DependencySource.MOCKED, side_effect_tags=["payment"]
    )
    assert mocked.allowed_mode == DependencySource.MOCKED

    with pytest.raises(LiveExecutionDeniedError):
        guard.authorize_span_execution("generate_response", SpanKind.LLM, DependencySource.LIVE)

    with pytest.raises(LiveExecutionDeniedError):
        guard.authorize_span_execution(
            "charge_card", SpanKind.TOOL, DependencySource.LIVE, side_effect_tags=["payment"]
        )


def test_side_effect_tags_and_tool_heuristics_enforced_in_live_and_hybrid_modes() -> None:
    """Blocked tags and risky tool prefixes fail unless allow_live_side_effects + exact allowlist."""
    # Live mode with allow_live_side_effects=False blocks tagged & heuristic tools.
    strict_live = ReplayConfig(
        mode=ReplayMode.LIVE,
        span_overrides={},
        safety_policy=SafetyPolicy(
            allow_live_side_effects=False,
            approved_live_tools=("search_customer", "refund_order"),
            max_duration_ms=5000,
            max_tokens=1000,
            max_cost_usd=0.05,
        ),
    )
    guard = ReplaySafetyGuard(strict_live)

    # Read-only allowlisted tool and LLM call pass.
    assert (
        guard.authorize_span_execution(
            "search_customer", SpanKind.TOOL, DependencySource.LIVE
        ).allowed_mode
        == DependencySource.LIVE
    )
    assert (
        guard.authorize_span_execution(
            "generate_response", SpanKind.LLM, DependencySource.LIVE
        ).allowed_mode
        == DependencySource.LIVE
    )

    # Unlisted read tool -> LiveExecutionDeniedError.
    with pytest.raises(LiveExecutionDeniedError):
        guard.authorize_span_execution("unknown_tool", SpanKind.TOOL, DependencySource.LIVE)

    # Tagged side effects -> UnsafeSideEffectError even if tool name is in approved_live_tools
    # because allow_live_side_effects is False!
    for tag in ("payment", "email", "delete", "write_external"):
        with pytest.raises(UnsafeSideEffectError):
            guard.authorize_span_execution(
                "search_customer",
                SpanKind.TOOL,
                DependencySource.LIVE,
                side_effect_tags=[tag],
            )

    # Tool-name heuristic blocks refund_order while allow_live_side_effects=False.
    assert "name_heuristic:refund" in detect_high_risk_tool_tags("refund_order")
    with pytest.raises(UnsafeSideEffectError):
        guard.authorize_span_execution("refund_order", SpanKind.TOOL, DependencySource.LIVE)

    # With BOTH allow_live_side_effects=True AND exact tool name allowlisted -> allowed;
    # non-allowlisted risky tool still blocked.
    permissive = ReplayConfig(
        mode=ReplayMode.LIVE,
        span_overrides={},
        safety_policy=SafetyPolicy(
            allow_live_side_effects=True,
            approved_live_tools=("send_email_receipt",),
            max_duration_ms=5000,
            max_tokens=1000,
            max_cost_usd=0.05,
        ),
    )
    permissive_guard = ReplaySafetyGuard(permissive)
    decision = permissive_guard.authorize_span_execution(
        "send_email_receipt",
        SpanKind.TOOL,
        DependencySource.LIVE,
        side_effect_tags=["email"],
    )
    assert decision.allowed_mode == DependencySource.LIVE
    assert "email" in decision.matched_risk_tags

    with pytest.raises(UnsafeSideEffectError):
        permissive_guard.authorize_span_execution(
            "delete_user_account",
            SpanKind.TOOL,
            DependencySource.LIVE,
            side_effect_tags=["delete"],
        )


def test_budget_guard_trips_on_duration_tokens_and_cost() -> None:
    """BudgetGuard raises ReplayBudgetExceededError immediately on any breached cap."""
    now = [100.0]

    def fake_clock() -> float:
        return now[0]

    policy = SafetyPolicy(
        max_duration_ms=500,
        max_tokens=100,
        max_cost_usd=0.01,
    )
    budget = BudgetGuard(policy, clock_fn=fake_clock)

    now[0] = 100.2  # 200ms elapsed
    snap = budget.record_usage(tokens=60, cost_usd=0.005)
    assert snap.total_tokens == 60
    assert budget.snapshot().elapsed_ms == pytest.approx(200.0)

    with pytest.raises(ValueError):
        budget.record_usage(tokens=-1)

    with pytest.raises(ReplayBudgetExceededError, match="max_tokens"):
        budget.record_usage(tokens=45, cost_usd=0.001)

    cost_budget = BudgetGuard(SafetyPolicy(max_cost_usd=0.01), clock_fn=fake_clock)
    with pytest.raises(ReplayBudgetExceededError, match="max_cost_usd"):
        cost_budget.record_usage(tokens=10, cost_usd=0.02)

    now[0] = 101.0  # 800ms after cost_budget started? Let's test dedicated duration guard cleanly.
    dur_budget = BudgetGuard(SafetyPolicy(max_duration_ms=250), clock_fn=fake_clock)
    now[0] = 101.3  # +300ms > 250ms
    with pytest.raises(ReplayBudgetExceededError, match="max_duration_ms"):
        dur_budget.check_duration()


def test_source_trace_immutability_checks() -> None:
    """Immutability guard allocates distinct trace IDs and rejects source ID reuse or mutation."""
    trace, _ = _make_sample_trace()
    identity = create_replay_run_identity(trace.trace_id)
    assert identity.replay_id != trace.trace_id
    assert identity.result_trace_id != trace.trace_id

    orig_digest = canonical_sha256(trace)
    assert_source_trace_immutable(
        trace,
        result_trace_id=identity.result_trace_id,
        original_trace_sha256=orig_digest,
    )

    with pytest.raises(UnsafeSideEffectError, match="result_trace_id"):
        assert_source_trace_immutable(
            trace,
            result_trace_id=trace.trace_id,
            original_trace_sha256=orig_digest,
        )

    mutated = trace.model_copy(update={"status": ExecutionStatus.ERROR})
    with pytest.raises(UnsafeSideEffectError, match="modified"):
        assert_source_trace_immutable(
            mutated,
            result_trace_id=identity.result_trace_id,
            original_trace_sha256=orig_digest,
        )


def test_fixture_store_resolves_recorded_artifacts_mocks_and_live_overrides() -> None:
    """FixtureStore dereferences inline_artifacts and respects span_id/name mock/live overrides."""
    trace, raw_artifacts = _make_sample_trace()
    bundle = ReplayBundleExporter().export(trace, raw_artifacts=raw_artifacts)

    hybrid_cfg = ReplayConfig(
        mode=ReplayMode.HYBRID,
        span_overrides={
            "search_customer": SpanOverride(
                dependency_source=DependencySource.MOCKED,
                mock_payload={"tier": "mocked-vip"},
                reason="Mock CRM response",
            ),
            LLM_SPAN_ID: SpanOverride(
                dependency_source=DependencySource.LIVE,
                reason="Run LLM live",
            ),
        },
        safety_policy=SafetyPolicy(
            allow_live_side_effects=False,
            max_duration_ms=10_000,
            max_tokens=2000,
            max_cost_usd=0.05,
        ),
    )
    store = FixtureStore(bundle, config=hybrid_cfg)

    # Recorded span without override -> recorded provenance
    root_fix = store.resolve_span(span_id=ROOT_SPAN_ID)
    assert root_fix is not None
    assert root_fix.dependency_source == DependencySource.RECORDED
    assert root_fix.resolved_output == {"done": True}

    # Lookup by span_name + input_hash
    llm_recorded_only = FixtureStore(bundle).resolve_span(
        span_name="generate_response",
        input_payload=raw_artifacts[ARTIFACT_ID],
    )
    assert llm_recorded_only is not None
    assert llm_recorded_only.resolved_input == raw_artifacts[ARTIFACT_ID]

    # Mocked override on search_customer
    mocked_tool = store.resolve_span(span_id=TOOL_SPAN_ID, span_name="search_customer")
    assert mocked_tool is not None
    assert mocked_tool.dependency_source == DependencySource.MOCKED
    assert mocked_tool.resolved_output == {"tier": "mocked-vip"}
    assert mocked_tool.override_reason == "Mock CRM response"

    # Live override by span_id on generate_response
    live_llm = store.resolve_span(span_id=LLM_SPAN_ID, span_name="generate_response")
    assert live_llm is not None
    assert live_llm.dependency_source == DependencySource.LIVE
    assert live_llm.resolved_input == raw_artifacts[ARTIFACT_ID]
    assert live_llm.resolved_output is None

    assert store.resolve_span(span_name="missing_span") is None
