"""Span handle, OpenInference attribute helpers, redaction hook, and contract export."""

from __future__ import annotations

import threading
import time
import traceback
from collections.abc import Mapping
from typing import cast

from agentreplay.context import generate_uuid7, utc_now_iso
from agentreplay.redaction import RedactionStats, Redactor
from agentreplay_contracts.models import (
    AttributeMap,
    DependencySource,
    ErrorDetail,
    Event,
    ExecutionStatus,
    PayloadValue,
    ReplayProvenance,
    SpanKind,
    TokenUsage,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)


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
        redactor: Redactor | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.span_id: str = span_id
        self.trace_id: str = trace_id
        self.parent_span_id: str | None = parent_span_id
        self.kind: SpanKind = _coerce_span_kind(kind)
        cleaned_name = name.strip()
        self.name: str = cleaned_name or "unnamed_span"
        self.is_recording: bool = is_recording
        self._redactor: Redactor = redactor or Redactor()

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
        self._redaction_stats = RedactionStats()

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
            return self._redaction_stats.total_redactions

    @property
    def redaction_stats(self) -> RedactionStats:
        with self._lock:
            return self._redaction_stats.snapshot()

    def set_input(self, data: object) -> Span:
        """Redact and record span input payload before transport/serialization."""
        coerced, local_stats = self._redactor.redact_with_stats(data, is_payload=True)
        with self._lock:
            self._input = coerced
            self._redaction_stats.merge_from(local_stats)
        return self

    def set_output(self, data: object) -> Span:
        """Redact and record span output payload before transport/serialization."""
        coerced, local_stats = self._redactor.redact_with_stats(data, is_payload=True)
        with self._lock:
            self._output = coerced
            self._redaction_stats.merge_from(local_stats)
        return self

    def set_attribute(self, key: str, value: object) -> Span:
        """Redact and set an OpenTelemetry/OpenInference attribute on the span."""
        if not key:
            return self
        coerced, local_stats = self._redactor.redact_attribute(key, value)
        with self._lock:
            self._attributes[key] = coerced
            self._redaction_stats.merge_from(local_stats)

            if (
                key == "llm.provider"
                and isinstance(coerced, str)
                and coerced.strip()
                and coerced != self._redactor.config.replacement
            ):
                self._provider = coerced.strip()
            elif (
                key == "llm.model_name"
                and isinstance(coerced, str)
                and coerced.strip()
                and coerced != self._redactor.config.replacement
            ):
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
        """Attach a redacted point-in-time Event validated against the v1.0 Event schema."""
        cleaned_name = name.strip() or "event"
        coerced_payload, payload_stats = self._redactor.redact_with_stats(
            payload,
            is_payload=True,
        )
        coerced_attrs: AttributeMap = {}
        combined_stats = payload_stats
        if attributes is not None:
            for k, v in attributes.items():
                coerced_v, attr_stats = self._redactor.redact_attribute(k, v)
                coerced_attrs[k] = coerced_v
                combined_stats.merge_from(attr_stats)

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
            self._redaction_stats.merge_from(combined_stats)
        return self

    def record_exception(self, exc: BaseException, *, retryable: bool = False) -> Span:
        """Scrub and record exception details without suppressing the exception."""
        exc_type = type(exc).__name__ or "Exception"
        raw_message = str(exc) or exc_type
        formatted_tb = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        ).strip()
        raw_tb: str | None = formatted_tb or None

        (clean_type, clean_msg, clean_tb), err_stats = self._redactor.redact_error(
            exc_type,
            raw_message,
            raw_tb,
        )
        detail = ErrorDetail(
            type=clean_type or exc_type,
            message=clean_msg or exc_type,
            stacktrace=clean_tb,
            retryable=retryable,
        )
        with self._lock:
            self._error = detail
            self._status = ExecutionStatus.ERROR
            self._redaction_stats.merge_from(err_stats)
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
