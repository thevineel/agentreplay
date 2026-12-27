"""Strict Pydantic v2 models mirroring AgentReplay v1.0 JSON Schemas."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION: Literal["1.0"] = "1.0"
DEFAULT_BLOCKED_SIDE_EFFECT_TAGS: tuple[str, ...] = (
    "payment",
    "email",
    "delete",
    "write_external",
)

UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[47][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)
TIMESTAMP_UTC_PATTERN = re.compile(
    r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d"
    r"(\.\d{1,9})?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$"
)
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _validate_uuid(value: str) -> str:
    if not UUID_PATTERN.fullmatch(value):
        msg = f"Expected UUIDv4 or UUIDv7 string, got {value!r}"
        raise ValueError(msg)
    return value


def _validate_timestamp_utc(value: str) -> str:
    if not TIMESTAMP_UTC_PATTERN.fullmatch(value):
        msg = f"Expected ISO-8601 UTC timestamp with Z or explicit offset, got {value!r}"
        raise ValueError(msg)
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    # Truncate nanoseconds to microseconds for stdlib datetime.fromisoformat compatibility
    if "." in normalized:
        head, tail = normalized.split(".", 1)
        tz_idx = max(tail.find("+"), tail.find("-"))
        frac = tail[:tz_idx]
        tz = tail[tz_idx:]
        normalized = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        msg = f"Invalid calendar timestamp {value!r}: {exc}"
        raise ValueError(msg) from exc
    if parsed.tzinfo is None:
        msg = f"Timestamp must include explicit UTC Z or offset: {value!r}"
        raise ValueError(msg)
    return value


def _validate_sha256_hex(value: str) -> str:
    if not SHA256_HEX_PATTERN.fullmatch(value):
        msg = f"Expected 64-character lowercase hex SHA-256 digest, got {value!r}"
        raise ValueError(msg)
    return value


def _validate_unique_non_empty_strings(values: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    for item in values:
        if not item:
            msg = "List entries must be non-empty strings"
            raise ValueError(msg)
        if item in seen:
            msg = f"Duplicate entry not allowed: {item!r}"
            raise ValueError(msg)
        seen.add(item)
    return values


UUIDStr = Annotated[str, AfterValidator(_validate_uuid)]
TimestampUTCStr = Annotated[str, AfterValidator(_validate_timestamp_utc)]
SHA256HexStr = Annotated[str, AfterValidator(_validate_sha256_hex)]
UniqueStrTuple = Annotated[tuple[str, ...], AfterValidator(_validate_unique_non_empty_strings)]
NonEmptyStr = Annotated[str, Field(min_length=1)]

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type AttributeValue = str | int | float | bool | list[JsonScalar] | dict[str, JsonValue] | None
type AttributeMap = dict[str, AttributeValue]


class _ContractModel(BaseModel):
    """Base model enforcing immutability and forbidding unexpected fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanKind(StrEnum):
    """Execution span kind aligned with OpenInference semantic conventions."""

    AGENT = "agent"
    LLM = "llm"
    TOOL = "tool"
    RETRIEVER = "retriever"
    EMBEDDING = "embedding"
    CHAIN = "chain"


class ExecutionStatus(StrEnum):
    """Execution status aligned with OpenTelemetry SpanStatusCode plus cancellation."""

    OK = "ok"
    ERROR = "error"
    UNSET = "unset"
    CANCELLED = "cancelled"


class DependencySource(StrEnum):
    """Provenance of a dependency output during capture or replay."""

    RECORDED = "recorded"
    MOCKED = "mocked"
    LIVE = "live"


class ReplayMode(StrEnum):
    """Replay execution mode."""

    RECORDED = "recorded"
    HYBRID = "hybrid"
    LIVE = "live"


class ErrorDetail(_ContractModel):
    """Structured, redacted error detail."""

    type: NonEmptyStr
    message: NonEmptyStr
    stacktrace: str | None = None
    retryable: bool


class TokenUsage(_ContractModel):
    """LLM token usage and optional estimated cost."""

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)


class ArtifactRef(_ContractModel):
    """Pointer to a redacted, checksummed payload in object storage."""

    artifact_id: UUIDStr
    object_key: NonEmptyStr
    content_type: NonEmptyStr
    sha256_checksum: SHA256HexStr
    size_bytes: int = Field(ge=0)
    redacted: bool


type PayloadValue = ArtifactRef | JsonValue


class ReplayProvenance(_ContractModel):
    """Replay provenance metadata attached to every span."""

    dependency_source: DependencySource
    source_span_id: UUIDStr | None


class RedactionSummary(_ContractModel):
    """Summary of SDK-side redaction applied prior to transport."""

    redacted: bool
    fields_redacted: int = Field(ge=0)
    rules_applied: UniqueStrTuple
    strategy: str | None = None


class Event(_ContractModel):
    """Point-in-time execution event tied to a span."""

    event_id: UUIDStr
    span_id: UUIDStr
    event_type: NonEmptyStr
    timestamp: TimestampUTCStr
    payload: PayloadValue
    attributes: AttributeMap = Field(default_factory=dict)


class Span(_ContractModel):
    """OpenTelemetry/OpenInference-aligned execution span with replay provenance."""

    span_id: UUIDStr
    trace_id: UUIDStr
    parent_span_id: UUIDStr | None
    kind: SpanKind
    name: NonEmptyStr
    status: ExecutionStatus
    started_at: TimestampUTCStr
    ended_at: TimestampUTCStr | None
    duration_ms: float | None = Field(ge=0)
    attributes: AttributeMap
    provider: NonEmptyStr | None
    model: NonEmptyStr | None
    usage: TokenUsage | None
    input: PayloadValue
    output: PayloadValue
    error: ErrorDetail | None
    events: tuple[Event, ...]
    replay_provenance: ReplayProvenance

    @model_validator(mode="after")
    def _enforce_error_detail_on_error_status(self) -> Self:
        if self.status == ExecutionStatus.ERROR and self.error is None:
            msg = "Spans with status='error' must provide a non-null 'error' ErrorDetail."
            raise ValueError(msg)
        return self


class Trace(_ContractModel):
    """Multi-span execution trace scoped to a tenant project."""

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    trace_id: UUIDStr
    project_id: UUIDStr
    session_id: UUIDStr | None
    status: ExecutionStatus
    started_at: TimestampUTCStr
    ended_at: TimestampUTCStr | None
    root_span_id: UUIDStr
    spans: tuple[Span, ...] = Field(min_length=1)
    resource_attributes: AttributeMap
    redaction_summary: RedactionSummary


class SpanOverride(_ContractModel):
    """Per-span replay override directive."""

    dependency_source: DependencySource
    mock_payload: PayloadValue = None
    reason: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _require_mock_payload_when_mocked(self) -> Self:
        if (
            self.dependency_source == DependencySource.MOCKED
            and "mock_payload" not in self.model_fields_set
        ):
            msg = "SpanOverride with dependency_source='mocked' must explicitly provide 'mock_payload'."
            raise ValueError(msg)
        return self


class SafetyPolicy(_ContractModel):
    """Safety guardrails enforced during replay."""

    allow_live_side_effects: bool = False
    approved_live_tools: UniqueStrTuple = ()
    blocked_side_effect_tags: UniqueStrTuple = DEFAULT_BLOCKED_SIDE_EFFECT_TAGS
    max_duration_ms: int | None = Field(default=None, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)


class ReplayConfig(_ContractModel):
    """Deterministic replay configuration with schema-enforced safety controls."""

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    mode: ReplayMode = ReplayMode.RECORDED
    span_overrides: dict[str, SpanOverride]
    safety_policy: SafetyPolicy

    @model_validator(mode="after")
    def _enforce_mode_safety_invariants(self) -> Self:
        if self.mode == ReplayMode.RECORDED:
            if self.safety_policy.allow_live_side_effects:
                msg = "mode='recorded' forbids safety_policy.allow_live_side_effects=True."
                raise ValueError(msg)
            for key, override in self.span_overrides.items():
                if override.dependency_source == DependencySource.LIVE:
                    msg = (
                        f"mode='recorded' forbids live override for span {key!r}; "
                        "use 'recorded' or 'mocked'."
                    )
                    raise ValueError(msg)

        if self.mode == ReplayMode.LIVE:
            missing_limits: list[str] = []
            if self.safety_policy.max_duration_ms is None:
                missing_limits.append("max_duration_ms")
            if self.safety_policy.max_tokens is None:
                missing_limits.append("max_tokens")
            if self.safety_policy.max_cost_usd is None:
                missing_limits.append("max_cost_usd")
            if missing_limits:
                msg = "mode='live' requires explicit non-null safety_policy limits: " + ", ".join(
                    missing_limits
                )
                raise ValueError(msg)
            if (
                self.safety_policy.allow_live_side_effects
                and len(self.safety_policy.approved_live_tools) == 0
            ):
                msg = (
                    "mode='live' with allow_live_side_effects=True requires a non-empty "
                    "safety_policy.approved_live_tools allowlist."
                )
                raise ValueError(msg)

        return self


class InlineArtifactEntry(_ContractModel):
    """Bundled, checksummed inline payload inside a portable replay artifact."""

    content_type: NonEmptyStr
    sha256_checksum: SHA256HexStr
    size_bytes: int = Field(ge=0)
    redacted: bool
    payload: JsonValue


class DependencyManifestItem(_ContractModel):
    """Entry describing a recorded or external dependency captured in a replay bundle."""

    span_id: UUIDStr
    span_name: NonEmptyStr
    kind: SpanKind
    dependency_source: DependencySource
    artifact_id: UUIDStr | None
    external_target: NonEmptyStr | None
    side_effect_tags: UniqueStrTuple
    cache_key: NonEmptyStr


class ReplayArtifact(_ContractModel):
    """Portable, sanitized .agentreplay.json replay bundle."""

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    bundle_id: UUIDStr
    exported_at: TimestampUTCStr
    bundle_sha256: SHA256HexStr
    redacted: bool
    source_trace: Trace
    inline_artifacts: dict[UUIDStr, InlineArtifactEntry]
    dependency_manifest: tuple[DependencyManifestItem, ...]
