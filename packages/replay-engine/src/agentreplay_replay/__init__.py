"""AgentReplay deterministic replay engine, `.agentreplay.json` bundle I/O, and safety guardrails."""

from agentreplay_replay.bundle import (
    ReplayBundleExporter,
    ReplayBundleLoader,
    build_dependency_manifest_only,
    canonical_json_bytes,
    canonical_sha256,
)
from agentreplay_replay.exceptions import (
    ArtifactChecksumError,
    ArtifactMissingError,
    BundleChecksumError,
    BundleSchemaError,
    LiveExecutionDeniedError,
    ReplayBudgetExceededError,
    ReplayEngineError,
    UnsafeSideEffectError,
)
from agentreplay_replay.fixtures import FixtureStore, SpanFixture
from agentreplay_replay.sandbox import (
    HIGH_RISK_TOOL_PREFIXES,
    BudgetGuard,
    BudgetSnapshot,
    ExecutionDecision,
    ReplayRunIdentity,
    ReplaySafetyGuard,
    assert_source_trace_immutable,
    create_replay_run_identity,
    default_recorded_config,
    detect_high_risk_tool_tags,
)

__all__ = [
    "HIGH_RISK_TOOL_PREFIXES",
    "ArtifactChecksumError",
    "ArtifactMissingError",
    "BudgetGuard",
    "BudgetSnapshot",
    "BundleChecksumError",
    "BundleSchemaError",
    "ExecutionDecision",
    "FixtureStore",
    "LiveExecutionDeniedError",
    "ReplayBudgetExceededError",
    "ReplayBundleExporter",
    "ReplayBundleLoader",
    "ReplayEngineError",
    "ReplayRunIdentity",
    "ReplaySafetyGuard",
    "SpanFixture",
    "UnsafeSideEffectError",
    "assert_source_trace_immutable",
    "build_dependency_manifest_only",
    "canonical_json_bytes",
    "canonical_sha256",
    "create_replay_run_identity",
    "default_recorded_config",
    "detect_high_risk_tool_tags",
]
