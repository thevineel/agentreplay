"""Non-negotiable replay safety guardrails, side-effect blocklists, budgets, and immutability."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass

from agentreplay.context import generate_uuid7
from agentreplay_contracts.models import (
    DEFAULT_BLOCKED_SIDE_EFFECT_TAGS,
    DependencySource,
    ReplayConfig,
    ReplayMode,
    SafetyPolicy,
    SpanKind,
    Trace,
)
from agentreplay_replay.bundle import canonical_sha256
from agentreplay_replay.exceptions import (
    LiveExecutionDeniedError,
    ReplayBudgetExceededError,
    UnsafeSideEffectError,
)

HIGH_RISK_TOOL_PREFIXES: tuple[str, ...] = (
    "charge_",
    "refund_",
    "transfer_",
    "pay_",
    "payout_",
    "wire_",
    "send_email",
    "email_",
    "send_sms",
    "send_webhook",
    "post_webhook",
    "delete_",
    "drop_",
    "destroy_",
    "revoke_",
    "remove_",
    "write_external",
)


def detect_high_risk_tool_tags(span_name: str) -> tuple[str, ...]:
    """Infer high-risk side-effect heuristics from a tool or action name."""
    lowered = span_name.strip().lower()
    matched: list[str] = []
    for prefix in HIGH_RISK_TOOL_PREFIXES:
        if lowered.startswith(prefix) or f".{prefix}" in lowered or f":{prefix}" in lowered:
            matched.append(f"name_heuristic:{prefix.rstrip('_')}")
    return tuple(sorted(set(matched)))


@dataclass(frozen=True, slots=True)
class ExecutionDecision:
    """Explicit authorization outcome before any dependency executes during replay."""

    span_name: str
    span_kind: SpanKind
    allowed_mode: DependencySource
    reason: str
    matched_risk_tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplayRunIdentity:
    """Distinct execution identifiers guaranteeing source trace immutability."""

    replay_id: str
    source_trace_id: str
    result_trace_id: str


def create_replay_run_identity(source_trace_id: str) -> ReplayRunIdentity:
    """Allocate a fresh replay_id and result_trace_id guaranteed distinct from `source_trace_id`."""
    replay_id = generate_uuid7()
    result_trace_id = generate_uuid7()
    while result_trace_id == source_trace_id:
        result_trace_id = generate_uuid7()
    return ReplayRunIdentity(
        replay_id=replay_id,
        source_trace_id=source_trace_id,
        result_trace_id=result_trace_id,
    )


def assert_source_trace_immutable(
    source_trace: Trace,
    *,
    result_trace_id: str,
    original_trace_sha256: str,
) -> None:
    """Verify replay never reused source_trace_id or mutated the original Trace record."""
    if result_trace_id == source_trace.trace_id:
        msg = (
            f"Replay immutability violation: result_trace_id {result_trace_id!r} matches "
            "source_trace.trace_id."
        )
        raise UnsafeSideEffectError(msg)
    current_sha = canonical_sha256(source_trace)
    if current_sha != original_trace_sha256:
        msg = "Replay immutability violation: source_trace was modified during replay."
        raise UnsafeSideEffectError(msg)


def default_recorded_config() -> ReplayConfig:
    """Construct the safe-by-default Mode A (Recorded / Offline) ReplayConfig."""
    return ReplayConfig(
        mode=ReplayMode.RECORDED,
        span_overrides={},
        safety_policy=SafetyPolicy(
            allow_live_side_effects=False,
            approved_live_tools=(),
            blocked_side_effect_tags=DEFAULT_BLOCKED_SIDE_EFFECT_TAGS,
        ),
    )


class ReplaySafetyGuard:
    """Fail-closed policy guard blocking unauthorized live execution and external side effects."""

    def __init__(self, config: ReplayConfig | None = None) -> None:
        self.config: ReplayConfig = config or default_recorded_config()
        self.policy: SafetyPolicy = self.config.safety_policy
        self._blocked_tags: frozenset[str] = frozenset(
            tag.strip().lower()
            for tag in (*DEFAULT_BLOCKED_SIDE_EFFECT_TAGS, *self.policy.blocked_side_effect_tags)
            if tag.strip()
        )
        self._approved_tools: frozenset[str] = frozenset(self.policy.approved_live_tools)

    def authorize_span_execution(
        self,
        span_name: str,
        span_kind: SpanKind | str,
        requested_mode: DependencySource | str = DependencySource.RECORDED,
        side_effect_tags: Sequence[str] = (),
    ) -> ExecutionDecision:
        """Validate whether a span may run in `requested_mode`; fail closed on any violation."""
        kind = span_kind if isinstance(span_kind, SpanKind) else SpanKind(span_kind)
        mode = (
            requested_mode
            if isinstance(requested_mode, DependencySource)
            else DependencySource(requested_mode)
        )

        if mode in (DependencySource.RECORDED, DependencySource.MOCKED):
            return ExecutionDecision(
                span_name=span_name,
                span_kind=kind,
                allowed_mode=mode,
                reason=f"Offline/fixture execution ({mode.value}) permitted.",
            )

        # Mode is LIVE beyond this point — apply strict fail-closed checks.
        if self.config.mode == ReplayMode.RECORDED:
            msg = (
                f"Live execution denied for {span_name!r} ({kind.value}): "
                "replay mode is 'recorded' (Mode A offline default)."
            )
            raise LiveExecutionDeniedError(msg)

        if self.config.mode == ReplayMode.LIVE and (
            self.policy.max_duration_ms is None
            or self.policy.max_tokens is None
            or self.policy.max_cost_usd is None
        ):
            msg = (
                f"Live execution denied for {span_name!r}: 'live' mode requires "
                "max_duration_ms, max_tokens, and max_cost_usd limits."
            )
            raise LiveExecutionDeniedError(msg)

        normalized_tags = {
            tag.strip().lower() for tag in side_effect_tags if tag is not None and tag.strip()
        }
        matched_blocked = sorted(normalized_tags & self._blocked_tags)
        matched_heuristics = detect_high_risk_tool_tags(span_name)
        all_risk_markers = tuple(sorted({*matched_blocked, *matched_heuristics}))

        is_approved_tool = span_name in self._approved_tools
        if all_risk_markers:
            if self.policy.allow_live_side_effects and is_approved_tool:
                return ExecutionDecision(
                    span_name=span_name,
                    span_kind=kind,
                    allowed_mode=DependencySource.LIVE,
                    reason=(
                        f"Explicitly authorized live side-effect tool {span_name!r} "
                        "(allow_live_side_effects=True and allowlisted)."
                    ),
                    matched_risk_tags=all_risk_markers,
                )
            msg = (
                f"Blocked unsafe live side-effect for {span_name!r} ({kind.value}) "
                f"with risk markers {list(all_risk_markers)}: requires both "
                "allow_live_side_effects=True and explicit approved_live_tools entry."
            )
            raise UnsafeSideEffectError(msg)

        if kind == SpanKind.TOOL and not is_approved_tool:
            msg = (
                f"Live tool execution denied for {span_name!r}: tool is not present in "
                "safety_policy.approved_live_tools."
            )
            raise LiveExecutionDeniedError(msg)

        return ExecutionDecision(
            span_name=span_name,
            span_kind=kind,
            allowed_mode=DependencySource.LIVE,
            reason=f"Live {kind.value} execution permitted under {self.config.mode.value} policy.",
        )


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    """Point-in-time resource consumption tracked by BudgetGuard."""

    elapsed_ms: float
    total_tokens: int
    total_cost_usd: float


class BudgetGuard:
    """Runtime resource enforcer aborting replay immediately when caps are breached."""

    def __init__(
        self,
        policy: SafetyPolicy,
        *,
        clock_fn: object | None = None,
    ) -> None:
        self.policy = policy
        self._clock_fn = clock_fn if callable(clock_fn) else time.monotonic
        self._started_s: float = float(self._clock_fn())
        self.total_tokens: int = 0
        self.total_cost_usd: float = 0.0

    def elapsed_ms(self) -> float:
        """Return wall-clock duration in milliseconds since BudgetGuard initialization."""
        now_s = float(self._clock_fn())
        return round(max(0.0, (now_s - self._started_s) * 1000.0), 3)

    def check_duration(self) -> float:
        """Raise ReplayBudgetExceededError if elapsed duration exceeds max_duration_ms."""
        elapsed = self.elapsed_ms()
        if self.policy.max_duration_ms is not None and elapsed > self.policy.max_duration_ms:
            msg = (
                f"Replay exceeded max_duration_ms={self.policy.max_duration_ms} "
                f"(elapsed={elapsed:.2f}ms)."
            )
            raise ReplayBudgetExceededError(msg)
        return elapsed

    def record_usage(
        self,
        *,
        tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> BudgetSnapshot:
        """Accumulate tokens/cost and abort immediately if any budget cap is exceeded."""
        elapsed = self.check_duration()

        if tokens < 0 or cost_usd < 0:
            msg = "Token and cost increments must be non-negative."
            raise ValueError(msg)

        self.total_tokens += tokens
        self.total_cost_usd = round(self.total_cost_usd + cost_usd, 10)

        if self.policy.max_tokens is not None and self.total_tokens > self.policy.max_tokens:
            msg = f"Replay exceeded max_tokens={self.policy.max_tokens} (used={self.total_tokens})."
            raise ReplayBudgetExceededError(msg)

        if self.policy.max_cost_usd is not None and self.total_cost_usd > self.policy.max_cost_usd:
            msg = (
                f"Replay exceeded max_cost_usd={self.policy.max_cost_usd} "
                f"(used=${self.total_cost_usd:.6f})."
            )
            raise ReplayBudgetExceededError(msg)

        return BudgetSnapshot(
            elapsed_ms=elapsed,
            total_tokens=self.total_tokens,
            total_cost_usd=self.total_cost_usd,
        )

    def snapshot(self) -> BudgetSnapshot:
        """Return current duration, token, and cost consumption."""
        return BudgetSnapshot(
            elapsed_ms=self.elapsed_ms(),
            total_tokens=self.total_tokens,
            total_cost_usd=self.total_cost_usd,
        )
