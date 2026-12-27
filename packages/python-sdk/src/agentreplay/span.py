"""Span handle, JSON/OpenInference coercion, sanitization, and contract export."""

from __future__ import annotations

import math
import re
import threading
import time
import traceback
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from pydantic import BaseModel

from agentreplay.context import generate_uuid7, utc_now_iso
from agentreplay_contracts.models import (
    AttributeMap,
    AttributeValue,
    DependencySource,
    ErrorDetail,
    Event,
    ExecutionStatus,
    JsonScalar,
    JsonValue,
    PayloadValue,
    ReplayProvenance,
    SpanKind,
    TokenUsage,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)

_REDACTED_MARKER = "[REDACTED]"
_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "authorization",
        "auth_token",
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "secret",
        "secret_key",
        "password",
        "passwd",
        "private_key",
        "aws_secret_access_key",
    }
)
_SECRET_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{12,}"), "[REDACTED_API_KEY]"),
    (
        re.compile(
            r"(?i)\b(api_key|apikey|authorization|access_token|refresh_token|client_secret|password|secret)\s*([=:])\s*([^\s,'\"&;]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"://([^:/@\s]+):([^/@\s]+)@"), r"://\1:[REDACTED]@"),
)


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def sanitize_text(text: str) -> tuple[str, int]:
    """Scrub common inline credentials/tokens from error messages and stacktraces."""
    redactions = 0
    current = text
    for pattern, replacement in _SECRET_VALUE_PATTERNS:
        current, count = pattern.subn(replacement, current)
        redactions += count
    return current, redactions


def _coerce_json_value(value: object, *, _depth: int = 0) -> tuple[JsonValue, int]:
    """Convert arbitrary Python values to contract-safe JsonValue with secret-key redaction."""
    if _depth >= 16:
        return "[MAX_DEPTH_TRUNCATED]", 0

    if value is None or isinstance(value, bool | int):
        return value, 0

    if isinstance(value, float):
        if math.isfinite(value):
            return value, 0
        return str(value), 0

    if isinstance(value, str):
        return sanitize_text(value)

    if isinstance(value, UUID | Path):
        return str(value), 0

    if isinstance(value, datetime | date):
        return value.isoformat(), 0

    if isinstance(value, bytes):
        return f"<bytes len={len(value)}>", 0

    if isinstance(value, BaseModel):
        return _coerce_json_value(value.model_dump(mode="python"), _depth=_depth + 1)

    if is_dataclass(value) and not isinstance(value, type):
        return _coerce_json_value(asdict(value), _depth=_depth + 1)

    if isinstance(value, Mapping):
        redactions = 0
        result: dict[str, JsonValue] = {}
        for raw_key, raw_val in value.items():
            key_str = str(raw_key)
            if _normalize_key(key_str) in _SENSITIVE_KEY_NAMES:
                result[key_str] = _REDACTED_MARKER
                redactions += 1
            else:
                coerced_val, nested_redactions = _coerce_json_value(raw_val, _depth=_depth + 1)
                result[key_str] = coerced_val
                redactions += nested_redactions
        return result, redactions

    if isinstance(value, list | tuple | set | frozenset):
        redactions = 0
        items: list[JsonValue] = []
        for item in value:
            coerced_item, nested_redactions = _coerce_json_value(item, _depth=_depth + 1)
            items.append(coerced_item)
            redactions += nested_redactions
        return items, redactions

    return sanitize_text(repr(value))


def _coerce_attribute_value(value: object) -> tuple[AttributeValue, int]:
    """Coerce a value into an OpenTelemetry/OpenInference AttributeValue."""
    coerced, redactions = _coerce_json_value(value)
    if isinstance(coerced, list):
        scalar_list: list[JsonScalar] = [
            item if isinstance(item, str | int | float | bool) or item is None else str(item)
            for item in coerced
        ]
        return scalar_list, redactions
    return coerced, redactions


def _coerce_span_kind(kind: SpanKind | str) -> SpanKind:
    if isinstance(kind, SpanKind):
        return kind
    return SpanKind(kind.strip().lower())


def _coerce_status(status: ExecutionStatus | str) -> ExecutionStatus:
    if isinstance(status, ExecutionStatus):
        return status
    return ExecutionStatus(status.strip().lower())


class Span:
    """Mutable handle for an in-flight or completed AgentReplay execution span."""

    def __init__(
        self,
        *,
        span_id: str,
        trace_id: str,
        parent_span_id: str | None,
        kind: SpanKind | str,
        name: str,
        started_at: str | None = None,
        attributes: Mapping[str, object] | None = None,
        input_data: object = None,
        provider: str | None = None,
        model: str | None = None,
        dependency_source: DependencySource | str = DependencySource.RECORDED,
        source_span_id: str | None = None,
        is_recording: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self.span_id: str = span_id
        self.trace_id: str = trace_id
        self.parent_span_id: str | None = parent_span_id
        self.kind: SpanKind = _coerce_span_kind(kind)
        cleaned_name = name.strip()
        self.name: str = cleaned_name or "unnamed_span"
        self.is_recording: bool = is_recording

        self._started_at: str = started_at or utc_now_iso()
        self._start_ns: int = time.perf_counter_ns()
        self._ended_at: str | None = None
        self._duration_ms: float | None = None
        self._ended: bool = False

        self._status: ExecutionStatus = ExecutionStatus.UNSET
        self._attributes: AttributeMap = {
            "openinference.span.kind": self.kind.value.upper(),
        }
        self._provider: str | None = provider.strip() if provider and provider.strip() else None
        self._model: str | None = model.strip() if model and model.strip() else None
        self._usage: TokenUsage | None = None
        self._input: PayloadValue = None
        self._output: PayloadValue = None
        self._error: ErrorDetail | None = None
        self._events: list[Event] = []
        self._redacted_count: int = 0

        dep_src = (
            dependency_source
            if isinstance(dependency_source, DependencySource)
            else DependencySource(dependency_source.strip().lower())
        )
        self._replay_provenance = ReplayProvenance(
            dependency_source=dep_src,
            source_span_id=source_span_id,
        )

        if self._provider is not None:
            self._attributes["llm.provider"] = self._provider
        if self._model is not None:
            self._attributes["llm.model_name"] = self._model

        if attributes is not None:
            for k, v in attributes.items():
                self.set_attribute(k, v)

        if input_data is not None:
            self.set_input(input_data)

    @property
    def status(self) -> ExecutionStatus:
        with self._lock:
            return self._status

    @property
    def started_at(self) -> str:
        return self._started_at

    @property
    def ended_at(self) -> str | None:
        with self._lock:
            return self._ended_at

    @property
    def duration_ms(self) -> float | None:
        with self._lock:
            return self._duration_ms

    @property
    def is_ended(self) -> bool:
        with self._lock:
            return self._ended

    @property
    def redactions_applied(self) -> int:
        with self._lock:
            return self._redacted_count

    def set_input(self, data: object) -> Span:
        """Record redacted/coerced span input payload."""
        coerced, count = _coerce_json_value(data)
        with self._lock:
            self._input = coerced
            self._redacted_count += count
        return self

    def set_output(self, data: object) -> Span:
        """Record redacted/coerced span output payload."""
        coerced, count = _coerce_json_value(data)
        with self._lock:
            self._output = coerced
            self._redacted_count += count
        return self

    def set_attribute(self, key: str, value: object) -> Span:
        """Set an OpenTelemetry/OpenInference attribute on the span."""
        if not key:
            return self
        with self._lock:
            if _normalize_key(key) in _SENSITIVE_KEY_NAMES:
                self._attributes[key] = _REDACTED_MARKER
                self._redacted_count += 1
                return self

            coerced, count = _coerce_attribute_value(value)
            self._attributes[key] = coerced
            self._redacted_count += count

            if key == "llm.provider" and isinstance(coerced, str) and coerced.strip():
                self._provider = coerced.strip()
            elif key == "llm.model_name" and isinstance(coerced, str) and coerced.strip():
                self._model = coerced.strip()
        return self

    def set_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float | None = None,
        *,
        total_tokens: int | None = None,
    ) -> Span:
        """Record LLM token counts and optional estimated USD cost."""
        resolved_total = (
            total_tokens
            if total_tokens is not None
            else max(0, input_tokens) + max(0, output_tokens)
        )
        usage = TokenUsage(
            input_tokens=max(0, int(input_tokens)),
            output_tokens=max(0, int(output_tokens)),
            total_tokens=max(0, int(resolved_total)),
            estimated_cost_usd=float(cost_usd) if cost_usd is not None else None,
        )
        with self._lock:
            self._usage = usage
            self._attributes["llm.token_count.prompt"] = usage.input_tokens
            self._attributes["llm.token_count.completion"] = usage.output_tokens
            self._attributes["llm.token_count.total"] = usage.total_tokens
        return self

    def add_event(
        self,
        name: str,
        payload: object = None,
        attributes: Mapping[str, object] | None = None,
    ) -> Span:
        """Attach a point-in-time Event validated against the v1.0 Event schema."""
        cleaned_name = name.strip() or "event"
        coerced_payload, count = _coerce_json_value(payload)
        coerced_attrs: AttributeMap = {}
        if attributes is not None:
            for k, v in attributes.items():
                if _normalize_key(k) in _SENSITIVE_KEY_NAMES:
                    coerced_attrs[k] = _REDACTED_MARKER
                    count += 1
                else:
                    coerced_v, attr_count = _coerce_attribute_value(v)
                    coerced_attrs[k] = coerced_v
                    count += attr_count

        event = Event(
            event_id=generate_uuid7(),
            span_id=self.span_id,
            event_type=cleaned_name,
            timestamp=utc_now_iso(),
            payload=coerced_payload,
            attributes=coerced_attrs,
        )
        with self._lock:
            self._events.append(event)
            self._redacted_count += count
        return self

    def record_exception(self, exc: BaseException, *, retryable: bool = False) -> Span:
        """Record exception details and mark the span status as error without suppressing exc."""
        exc_type = type(exc).__name__ or "Exception"
        raw_message = str(exc) or exc_type
        sanitized_message, msg_redactions = sanitize_text(raw_message)

        formatted_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        sanitized_tb: str | None = None
        tb_redactions = 0
        if formatted_tb.strip():
            sanitized_tb, tb_redactions = sanitize_text(formatted_tb.strip())

        detail = ErrorDetail(
            type=exc_type,
            message=sanitized_message,
            stacktrace=sanitized_tb,
            retryable=retryable,
        )
        with self._lock:
            self._error = detail
            self._status = ExecutionStatus.ERROR
            self._redacted_count += msg_redactions + tb_redactions
        return self

    def end(self, status: ExecutionStatus | str | None = None) -> Span:
        """Finalize span timestamps, duration_ms, and terminal status (idempotent)."""
        with self._lock:
            if self._ended:
                return self

            self._ended_at = utc_now_iso()
            elapsed_ms = (time.perf_counter_ns() - self._start_ns) / 1_000_000.0
            self._duration_ms = round(max(0.0, elapsed_ms), 3)

            if status is not None:
                self._status = _coerce_status(status)
            elif self._status == ExecutionStatus.UNSET:
                self._status = ExecutionStatus.OK

            if self._status == ExecutionStatus.ERROR and self._error is None:
                self._error = ErrorDetail(
                    type="SpanError",
                    message="Span ended with error status",
                    stacktrace=None,
                    retryable=False,
                )

            self._ended = True
        return self

    def to_contract_model(self) -> ContractSpan:
        """Build and validate a strict agentreplay_contracts.Span Pydantic model."""
        with self._lock:
            return ContractSpan(
                span_id=self.span_id,
                trace_id=self.trace_id,
                parent_span_id=self.parent_span_id,
                kind=self.kind,
                name=self.name,
                status=self._status,
                started_at=self._started_at,
                ended_at=self._ended_at,
                duration_ms=self._duration_ms,
                attributes=dict(self._attributes),
                provider=self._provider,
                model=self._model,
                usage=self._usage,
                input=self._input,
                output=self._output,
                error=self._error,
                events=tuple(self._events),
                replay_provenance=self._replay_provenance,
            )

    def to_contract_dict(self) -> dict[str, object]:
        """Serialize this span into a schema_version='1.0' contract dictionary."""
        model = self.to_contract_model()
        return cast(dict[str, object], model.model_dump(mode="json"))
