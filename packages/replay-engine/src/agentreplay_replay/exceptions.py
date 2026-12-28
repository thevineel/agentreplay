"""Typed exceptions raised by AgentReplay's replay engine, bundle verifier, and safety guardrails."""

from __future__ import annotations


class ReplayEngineError(Exception):
    """Base exception for deterministic replay bundles, fixtures, and safety guardrails."""

    def __init__(self, message: str, *, code: str = "replay_engine_error") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BundleSchemaError(ReplayEngineError):
    """Raised when a `.agentreplay.json` bundle fails schema version or structural validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="bundle_schema_error")


class BundleChecksumError(ReplayEngineError):
    """Raised when a bundle's `bundle_sha256` fails canonical digest verification."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="bundle_checksum_error")


class ArtifactMissingError(ReplayEngineError):
    """Raised when a trace/event ArtifactRef is missing from `inline_artifacts`."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="artifact_missing_error")


class ArtifactChecksumError(ReplayEngineError):
    """Raised when an inline artifact fails SHA-256 checksum or byte-size verification."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="artifact_checksum_error")


class LiveExecutionDeniedError(ReplayEngineError):
    """Raised when live execution is requested in a disallowed mode or unapproved tool."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="live_execution_denied")


class UnsafeSideEffectError(ReplayEngineError):
    """Raised when a span tagged/named as a side-effecting action lacks explicit authorization."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="unsafe_side_effect_blocked")


class ReplayBudgetExceededError(ReplayEngineError):
    """Raised immediately when replay duration, token, or cost budgets are exceeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="replay_budget_exceeded")
