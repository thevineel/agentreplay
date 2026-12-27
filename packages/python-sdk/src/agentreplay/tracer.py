"""Core Tracer, sampling, trace assembly, and dual sync/async context managers."""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import Literal, Protocol, cast, runtime_checkable

from agentreplay.context import (
    ContextTokens,
    enter_span_context,
    exit_span_context,
    generate_uuid7,
    get_current_span_id,
    get_current_trace_id,
    get_trace_context,
    is_tracing_suppressed,
    normalize_optional_uuid,
    utc_now_iso,
)
from agentreplay.exceptions import ConfigurationError
from agentreplay.redaction import RedactionConfig, RedactionStats, Redactor
from agentreplay.span import Span
from agentreplay_contracts.models import (
    AttributeMap,
    DependencySource,
    ExecutionStatus,
    SpanKind,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)
from agentreplay_contracts.models import (
    Trace as ContractTrace,
)

_logger = logging.getLogger("agentreplay")


@runtime_checkable
class TraceSink(Protocol):
    """Pluggable exporter/queue hook invoked when spans or traces complete."""

    def on_span_end(self, span_data: dict[str, object]) -> None: ...

    def on_trace_end(self, trace_data: dict[str, object]) -> None: ...

    def flush(self) -> bool | None: ...

    def shutdown(self) -> None: ...


class InMemoryTraceSink:
    """Thread-safe in-memory sink primarily useful for local debugging and tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.spans: list[dict[str, object]] = []
        self.traces: list[dict[str, object]] = []
        self.flushed: bool = False
        self.is_shutdown: bool = False

    def on_span_end(self, span_data: dict[str, object]) -> None:
        with self._lock:
            self.spans.append(span_data)

    def on_trace_end(self, trace_data: dict[str, object]) -> None:
        with self._lock:
            self.traces.append(trace_data)

    def flush(self) -> None:
        with self._lock:
            self.flushed = True

    def shutdown(self) -> None:
        with self._lock:
            self.is_shutdown = True


@dataclass
class _ActiveTraceState:
    trace_id: str
    project_id: str
    session_id: str | None
    root_span_id: str
    started_at: str
    sampled: bool
    resource_attributes: AttributeMap
    redaction_stats: RedactionStats
    open_span_count: int = 0
    has_error: bool = False
    completed_spans: list[ContractSpan] = field(default_factory=list)


class _SpanContextManager:
    """Dual sync (`with`) and async (`async with`) context manager for Span."""

    def __init__(
        self,
        *,
        tracer: Tracer,
        name: str,
        kind: SpanKind | str,
        attributes: Mapping[str, object] | None,
        input_data: object,
        provider: str | None,
        model: str | None,
        session_id: str | None,
        dependency_source: DependencySource | str,
        source_span_id: str | None,
    ) -> None:
        self._tracer = tracer
        self._name = name
        self._kind = kind
        self._attributes = attributes
        self._input_data = input_data
        self._provider = provider
        self._model = model
        self._session_id = session_id
        self._dependency_source = dependency_source
        self._source_span_id = source_span_id

        self._span: Span | None = None
        self._tokens: ContextTokens | None = None

    def _enter(self) -> Span:
        span, tokens = self._tracer._start_span(
            name=self._name,
            kind=self._kind,
            attributes=self._attributes,
            input_data=self._input_data,
            provider=self._provider,
            model=self._model,
            session_id=self._session_id,
            dependency_source=self._dependency_source,
            source_span_id=self._source_span_id,
        )
        self._span = span
        self._tokens = tokens
        return span

    def _exit(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Literal[False]:
        _ = (exc_type, exc_tb)
        span = self._span
        tokens = self._tokens
        try:
            if span is not None:
                if tokens is not None and tokens.suppressed:
                    return False

                if exc_val is not None:
                    try:
                        span.record_exception(exc_val)
                    except Exception:
                        _logger.exception("AgentReplay failed to record span exception")
                    try:
                        span.end(ExecutionStatus.ERROR)
                    except Exception:
                        _logger.exception("AgentReplay failed to end error span")
                else:
                    try:
                        span.end()
                    except Exception:
                        _logger.exception("AgentReplay failed to end span")

                try:
                    self._tracer._finish_span(span)
                except Exception:
                    _logger.exception("AgentReplay failed to finalize span in trace state")
        finally:
            if tokens is not None:
                exit_span_context(tokens)
        # Never swallow or mutate exceptions raised by instrumented user code.
        return False

    def __enter__(self) -> Span:
        return self._enter()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Literal[False]:
        return self._exit(exc_type, exc_val, exc_tb)

    async def __aenter__(self) -> Span:
        return self._enter()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> Literal[False]:
        return self._exit(exc_type, exc_val, exc_tb)


class Tracer:
    """Manages trace creation, span linking, redaction, sampling, and sink emission."""

    def __init__(
        self,
        *,
        project_id: str,
        sampling_rate: float = 1.0,
        always_sample_errors: bool = False,
        sink: TraceSink | None = None,
        resource_attributes: Mapping[str, object] | None = None,
        redaction: RedactionConfig | Redactor | None = None,
    ) -> None:
        if not 0.0 <= sampling_rate <= 1.0:
            msg = f"sampling_rate must be between 0.0 and 1.0 inclusive, got {sampling_rate!r}"
            raise ConfigurationError(msg)

        self.project_id: str = project_id
        self.sampling_rate: float = float(sampling_rate)
        self.always_sample_errors: bool = bool(always_sample_errors)
        self._sink: TraceSink | None = sink

        if isinstance(redaction, Redactor):
            self._redactor = redaction
        else:
            self._redactor = Redactor(redaction)

        coerced_resource: AttributeMap = {}
        self._resource_redaction_stats = RedactionStats()
        if resource_attributes is not None:
            for k, v in resource_attributes.items():
                coerced_v, attr_stats = self._redactor.redact_attribute(k, v)
                coerced_resource[k] = coerced_v
                self._resource_redaction_stats.merge_from(attr_stats)
        self.resource_attributes: AttributeMap = coerced_resource

        self._lock = threading.RLock()
        self._active_traces: dict[str, _ActiveTraceState] = {}

    @property
    def redactor(self) -> Redactor:
        """Return the Redactor configured for this Tracer."""
        return self._redactor

    def should_sample(self, trace_id: str) -> bool:
        """Deterministically decide whether a trace_id is sampled in [0.0, 1.0]."""
        if self.sampling_rate <= 0.0:
            return False
        if self.sampling_rate >= 1.0:
            return True
        digest = hashlib.sha256(trace_id.encode("utf-8")).digest()
        # Convert 64-bit prefix to [0.0, 1.0)
        bucket = int.from_bytes(digest[:8], byteorder="big") / float(1 << 64)
        return bucket < self.sampling_rate

    def start_as_current_span(
        self,
        name: str,
        *,
        kind: SpanKind | str = SpanKind.CHAIN,
        attributes: Mapping[str, object] | None = None,
        input_data: object = None,
        provider: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
        dependency_source: DependencySource | str = DependencySource.RECORDED,
        source_span_id: str | None = None,
    ) -> _SpanContextManager:
        """Return a dual sync/async context manager opening a child or root span."""
        return _SpanContextManager(
            tracer=self,
            name=name,
            kind=kind,
            attributes=attributes,
            input_data=input_data,
            provider=provider,
            model=model,
            session_id=session_id,
            dependency_source=dependency_source,
            source_span_id=source_span_id,
        )

    def _start_span(
        self,
        *,
        name: str,
        kind: SpanKind | str,
        attributes: Mapping[str, object] | None,
        input_data: object,
        provider: str | None,
        model: str | None,
        session_id: str | None,
        dependency_source: DependencySource | str,
        source_span_id: str | None,
    ) -> tuple[Span, ContextTokens]:
        active_trace_id = get_current_trace_id()
        active_parent_id = get_current_span_id()
        existing_ctx = get_trace_context()

        span_id = generate_uuid7()
        if is_tracing_suppressed():
            noop_span = Span(
                span_id=span_id,
                trace_id=active_trace_id or generate_uuid7(),
                parent_span_id=active_parent_id,
                kind=kind,
                name=name,
                dependency_source=dependency_source,
                source_span_id=source_span_id,
                is_recording=False,
                redactor=self._redactor,
            )
            return noop_span, ContextTokens(suppressed=True)

        normalized_session = normalize_optional_uuid(session_id, namespace="session")

        if active_trace_id is None:
            trace_id = generate_uuid7()
            parent_span_id: str | None = None
            sampled = self.should_sample(trace_id)
        else:
            trace_id = active_trace_id
            parent_span_id = active_parent_id
            sampled = existing_ctx.sampled if existing_ctx is not None else True

        started_at = utc_now_iso()

        with self._lock:
            state = self._active_traces.get(trace_id)
            if state is None:
                state = _ActiveTraceState(
                    trace_id=trace_id,
                    project_id=self.project_id,
                    session_id=normalized_session,
                    root_span_id=span_id,
                    started_at=started_at,
                    sampled=sampled,
                    resource_attributes=dict(self.resource_attributes),
                    redaction_stats=self._resource_redaction_stats.snapshot(),
                )
                self._active_traces[trace_id] = state
            state.open_span_count += 1
            trace_sampled = state.sampled
            trace_session_id = state.session_id

        should_record = trace_sampled or self.always_sample_errors
        span = Span(
            span_id=span_id,
            trace_id=trace_id,
            parent_span_id=parent_span_id,
            kind=kind,
            name=name,
            started_at=started_at,
            attributes=attributes,
            input_data=input_data,
            provider=provider,
            model=model,
            dependency_source=dependency_source,
            source_span_id=source_span_id,
            is_recording=should_record,
            redactor=self._redactor,
        )

        tokens = enter_span_context(
            trace_id=trace_id,
            span_id=span_id,
            sampled=trace_sampled,
            project_id=self.project_id,
            session_id=trace_session_id,
            span_obj=span,
        )
        return span, tokens

    def _finish_span(self, span: Span) -> None:
        sink = self._sink
        should_emit_span_now = False
        promoted_trace_spans: list[ContractSpan] = []
        completed_trace: ContractTrace | None = None

        contract_span = span.to_contract_model()
        span_stats = span.redaction_stats

        with self._lock:
            state = self._active_traces.get(span.trace_id)
            if state is None:
                return

            if contract_span.status == ExecutionStatus.ERROR:
                state.has_error = True
            state.redaction_stats.merge_from(span_stats)

            if state.sampled or self.always_sample_errors:
                state.completed_spans.append(contract_span)

            should_emit_span_now = state.sampled
            state.open_span_count = max(0, state.open_span_count - 1)

            if state.open_span_count == 0:
                self._active_traces.pop(span.trace_id, None)
                should_emit_trace = state.sampled or (self.always_sample_errors and state.has_error)
                if should_emit_trace and state.completed_spans:
                    if not state.sampled and self.always_sample_errors and state.has_error:
                        promoted_trace_spans = list(state.completed_spans)
                    completed_trace = self._build_trace_model(state, span.ended_at)

        if sink is None:
            return

        if should_emit_span_now:
            self._safe_sink_call(
                sink.on_span_end,
                cast(dict[str, object], contract_span.model_dump(mode="json")),
            )

        for promoted_span in promoted_trace_spans:
            self._safe_sink_call(
                sink.on_span_end,
                cast(dict[str, object], promoted_span.model_dump(mode="json")),
            )

        if completed_trace is not None:
            self._safe_sink_call(
                sink.on_trace_end,
                cast(dict[str, object], completed_trace.model_dump(mode="json")),
            )

    def _build_trace_model(
        self,
        state: _ActiveTraceState,
        ended_at: str | None,
    ) -> ContractTrace:
        root_span = next(
            (s for s in state.completed_spans if s.span_id == state.root_span_id),
            state.completed_spans[-1],
        )
        trace_status = ExecutionStatus.ERROR if state.has_error else root_span.status
        summary = state.redaction_stats.to_redaction_summary(
            enabled=self._redactor.config.enabled,
            strategy=self._redactor.strategy_name,
        )
        return ContractTrace(
            schema_version="1.0",
            trace_id=state.trace_id,
            project_id=state.project_id,
            session_id=state.session_id,
            status=trace_status,
            started_at=state.started_at,
            ended_at=ended_at or root_span.ended_at or utc_now_iso(),
            root_span_id=state.root_span_id,
            spans=tuple(state.completed_spans),
            resource_attributes=state.resource_attributes,
            redaction_summary=summary,
        )

    @staticmethod
    def _safe_sink_call(
        fn: Callable[[dict[str, object]], None],
        payload: dict[str, object],
    ) -> None:
        try:
            fn(payload)
        except Exception:
            _logger.exception("AgentReplay sink emission failed; ignoring to protect host code")

    def flush(self) -> None:
        """Flush buffered trace data through the configured sink."""
        if self._sink is not None:
            try:
                self._sink.flush()
            except Exception:
                _logger.exception("AgentReplay sink flush failed")

    def shutdown(self) -> None:
        """Flush and shut down the configured sink."""
        if self._sink is not None:
            try:
                self._sink.shutdown()
            except Exception:
                _logger.exception("AgentReplay sink shutdown failed")
