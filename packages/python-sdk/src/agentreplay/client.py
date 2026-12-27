"""AgentReplay Python SDK client entrypoint and global configuration helpers."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Callable, Mapping
from typing import overload

from agentreplay.context import normalize_project_id
from agentreplay.decorators import TraceDecorator, _build_decorator
from agentreplay.redaction import RedactionConfig, Redactor
from agentreplay.tracer import Tracer, TraceSink, _SpanContextManager
from agentreplay_contracts.models import DependencySource, SpanKind

_DEFAULT_CLIENT_LOCK = threading.RLock()
_default_client: AgentReplay | None = None


class AgentReplay:
    """High-level AgentReplay SDK client managing Tracer lifecycle and sink hooks."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        endpoint: str | None = None,
        project: str | None = None,
        local_mode: bool = True,
        sampling_rate: float = 1.0,
        always_sample_errors: bool = False,
        sink: TraceSink | None = None,
        resource_attributes: Mapping[str, object] | None = None,
        redaction: RedactionConfig | None = None,
    ) -> None:
        # Never persist or serialize raw API keys into traces/logs; keep digest only for identity.
        self._api_key_sha256: str | None = (
            hashlib.sha256(api_key.encode("utf-8")).hexdigest() if api_key else None
        )
        self.endpoint: str | None = endpoint or os.environ.get("AGENTREPLAY_API_URL")
        self.project: str = project or "default"
        self.project_id: str = normalize_project_id(self.project)
        self.local_mode: bool = bool(local_mode)
        self.sampling_rate: float = float(sampling_rate)
        self.always_sample_errors: bool = bool(always_sample_errors)

        merged_resources: dict[str, object] = {
            "service.name": self.project,
            "agentreplay.sdk.language": "python",
            "agentreplay.local_mode": self.local_mode,
        }
        if resource_attributes is not None:
            merged_resources.update(resource_attributes)

        self._tracer = Tracer(
            project_id=self.project_id,
            sampling_rate=self.sampling_rate,
            always_sample_errors=self.always_sample_errors,
            sink=sink,
            resource_attributes=merged_resources,
            redaction=redaction,
        )

    @property
    def tracer(self) -> Tracer:
        """Return the underlying Tracer instance."""
        return self._tracer

    @property
    def redactor(self) -> Redactor:
        """Return the active SDK-side Redactor."""
        return self._tracer.redactor

    @property
    def api_key_fingerprint(self) -> str | None:
        """Return the SHA-256 hex digest of the configured API key (never the raw key)."""
        return self._api_key_sha256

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
        """Open a sync or async span linked to the active trace context."""
        return self._tracer.start_as_current_span(
            name,
            kind=kind,
            attributes=attributes,
            input_data=input_data,
            provider=provider,
            model=model,
            session_id=session_id,
            dependency_source=dependency_source,
            source_span_id=source_span_id,
        )

    @overload
    def trace[**P, R](self, fn: Callable[P, R]) -> Callable[P, R]: ...

    @overload
    def trace(
        self,
        fn: None = None,
        *,
        name: str | None = None,
        kind: SpanKind | str = SpanKind.CHAIN,
        attributes: Mapping[str, object] | None = None,
        capture_input: bool = True,
        capture_output: bool = True,
    ) -> TraceDecorator: ...

    def trace[**P, R](
        self,
        fn: Callable[P, R] | None = None,
        *,
        name: str | None = None,
        kind: SpanKind | str = SpanKind.CHAIN,
        attributes: Mapping[str, object] | None = None,
        capture_input: bool = True,
        capture_output: bool = True,
    ) -> Callable[P, R] | TraceDecorator:
        """Decorator binding traced sync/async functions to this AgentReplay client."""
        decorator = _build_decorator(
            tracer_provider=self,
            name=name,
            kind=kind,
            attributes=attributes,
            capture_input=capture_input,
            capture_output=capture_output,
        )
        if fn is not None:
            return decorator(fn)
        return decorator

    def flush(self) -> None:
        """Flush buffered spans/traces via the configured sink."""
        self._tracer.flush()

    def shutdown(self) -> None:
        """Flush and close the configured sink."""
        self._tracer.shutdown()

    def __repr__(self) -> str:
        return (
            f"AgentReplay(project={self.project!r}, project_id={self.project_id!r}, "
            f"local_mode={self.local_mode!r}, sampling_rate={self.sampling_rate!r}, "
            f"api_key_configured={self._api_key_sha256 is not None})"
        )


def get_default_client() -> AgentReplay:
    """Return or lazily create the module-level default AgentReplay client."""
    global _default_client
    with _DEFAULT_CLIENT_LOCK:
        if _default_client is None:
            _default_client = AgentReplay(local_mode=True)
        return _default_client


def configure(
    *,
    api_key: str | None = None,
    endpoint: str | None = None,
    project: str | None = None,
    local_mode: bool = True,
    sampling_rate: float = 1.0,
    always_sample_errors: bool = False,
    sink: TraceSink | None = None,
    resource_attributes: Mapping[str, object] | None = None,
    redaction: RedactionConfig | None = None,
) -> AgentReplay:
    """Replace the module-level default AgentReplay client used by bare @trace."""
    global _default_client
    with _DEFAULT_CLIENT_LOCK:
        _default_client = AgentReplay(
            api_key=api_key,
            endpoint=endpoint,
            project=project,
            local_mode=local_mode,
            sampling_rate=sampling_rate,
            always_sample_errors=always_sample_errors,
            sink=sink,
            resource_attributes=resource_attributes,
            redaction=redaction,
        )
        return _default_client
