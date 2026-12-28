"""Lossless OTLP JSON (ExportTraceServiceRequest) & OpenInference -> AgentReplay v1.0 translator."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from agentreplay_contracts.models import (
    SCHEMA_VERSION,
    UUID_PATTERN,
    AttributeValue,
    DependencySource,
    ErrorDetail,
    ExecutionStatus,
    JsonScalar,
    JsonValue,
    PayloadValue,
    RedactionSummary,
    ReplayProvenance,
    SpanKind,
    TokenUsage,
)
from agentreplay_contracts.models import (
    Event as ContractEvent,
)
from agentreplay_contracts.models import (
    Span as ContractSpan,
)
from agentreplay_contracts.models import (
    Trace as ContractTrace,
)
from backend.security.api_keys import TenantMismatchError

_ZERO_SPAN_ID_RE = re.compile(r"^0+$")

_OPENINFERENCE_KIND_MAP: dict[str, SpanKind] = {
    "AGENT": SpanKind.AGENT,
    "LLM": SpanKind.LLM,
    "TOOL": SpanKind.TOOL,
    "RETRIEVER": SpanKind.RETRIEVER,
    "EMBEDDING": SpanKind.EMBEDDING,
    "CHAIN": SpanKind.CHAIN,
    "GUARDRAIL": SpanKind.CHAIN,
    "EVALUATOR": SpanKind.CHAIN,
    "RERANKER": SpanKind.RETRIEVER,
    "UNKNOWN": SpanKind.CHAIN,
}


class OTLPTranslationError(Exception):
    """Raised when an incoming OTLP JSON payload is malformed or empty."""


class _OTLPBaseModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class OTLPKeyValue(_OTLPBaseModel):
    """OTLP Attribute key/value pair."""

    key: str
    value: dict[str, object] = Field(default_factory=dict)


class OTLPResource(_OTLPBaseModel):
    """OTLP Resource descriptor."""

    attributes: list[OTLPKeyValue] = Field(default_factory=list)


class OTLPStatus(_OTLPBaseModel):
    """OTLP Span status."""

    code: int | str = 0
    message: str | None = None


class OTLPEvent(_OTLPBaseModel):
    """OTLP Span point-in-time event."""

    timeUnixNano: int | str = 0
    name: str
    attributes: list[OTLPKeyValue] = Field(default_factory=list)


class OTLPSpan(_OTLPBaseModel):
    """OTLP Span entry."""

    traceId: str
    spanId: str
    parentSpanId: str | None = None
    name: str
    kind: int | str = 0
    startTimeUnixNano: int | str
    endTimeUnixNano: int | str | None = None
    attributes: list[OTLPKeyValue] = Field(default_factory=list)
    events: list[OTLPEvent] = Field(default_factory=list)
    status: OTLPStatus | None = None


class OTLPScope(_OTLPBaseModel):
    """OTLP InstrumentationScope metadata."""

    name: str | None = None
    version: str | None = None


class OTLPScopeSpan(_OTLPBaseModel):
    """OTLP ScopeSpans grouping."""

    scope: OTLPScope | None = None
    spans: list[OTLPSpan] = Field(default_factory=list)


class OTLPResourceSpan(_OTLPBaseModel):
    """OTLP ResourceSpans container."""

    resource: OTLPResource | None = None
    scopeSpans: list[OTLPScopeSpan] = Field(default_factory=list)


class ExportTraceServiceRequest(_OTLPBaseModel):
    """Canonical OTLP/HTTP JSON ExportTraceServiceRequest body."""

    resourceSpans: list[OTLPResourceSpan] = Field(default_factory=list)


def otlp_export_request_model() -> type[ExportTraceServiceRequest]:
    """Return the OTLP ExportTraceServiceRequest Pydantic model."""
    return ExportTraceServiceRequest


def _deterministic_uuid4(seed: str) -> str:
    digest = bytearray(hashlib.sha256(seed.encode("utf-8")).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def _normalize_trace_uuid(raw_trace_id: str) -> str:
    cleaned = raw_trace_id.strip()
    if not cleaned:
        raise OTLPTranslationError("OTLP span is missing traceId.")
    if UUID_PATTERN.fullmatch(cleaned):
        return cleaned.lower()
    return _deterministic_uuid4(f"agentreplay:otlp:trace:{cleaned.lower()}")


def _normalize_span_uuid(raw_trace_id: str, raw_span_id: str) -> str:
    cleaned = raw_span_id.strip()
    if not cleaned or _ZERO_SPAN_ID_RE.fullmatch(cleaned):
        raise OTLPTranslationError("OTLP span is missing valid non-zero spanId.")
    if UUID_PATTERN.fullmatch(cleaned):
        return cleaned.lower()
    return _deterministic_uuid4(f"agentreplay:otlp:span:{raw_trace_id.lower()}:{cleaned.lower()}")


def _normalize_optional_uuid(raw_value: str, *, namespace: str) -> str:
    cleaned = raw_value.strip()
    if UUID_PATTERN.fullmatch(cleaned):
        return cleaned.lower()
    return _deterministic_uuid4(f"agentreplay:otlp:{namespace}:{cleaned}")


def _nano_to_utc_iso(raw_nano: int | str) -> tuple[str, int]:
    try:
        ns = int(raw_nano)
    except (TypeError, ValueError) as exc:
        raise OTLPTranslationError(f"Invalid OTLP nanosecond timestamp: {raw_nano!r}") from exc
    if ns < 0:
        raise OTLPTranslationError(f"Negative OTLP nanosecond timestamp: {ns}")
    secs, rem_ns = divmod(ns, 1_000_000_000)
    micros = rem_ns // 1_000
    dt = datetime.fromtimestamp(secs, tz=UTC).replace(microsecond=micros)
    return dt.isoformat().replace("+00:00", "Z"), ns


def _decode_any_value(raw: object) -> JsonValue:
    if not isinstance(raw, dict):
        if raw is None or isinstance(raw, (str, int, float, bool)):
            return raw
        return str(raw)
    if "stringValue" in raw:
        val = raw["stringValue"]
        return val if isinstance(val, str) else str(val)
    if "boolValue" in raw:
        return bool(raw["boolValue"])
    if "intValue" in raw:
        try:
            return int(str(raw["intValue"]))
        except ValueError:
            return str(raw["intValue"])
    if "doubleValue" in raw:
        val = raw["doubleValue"]
        return float(val) if isinstance(val, (int, float, str)) else 0.0
    if "bytesValue" in raw:
        return str(raw["bytesValue"])
    if "arrayValue" in raw:
        arr = raw["arrayValue"]
        if isinstance(arr, dict) and isinstance(arr.get("values"), list):
            return [_decode_any_value(item) for item in arr["values"]]
        return []
    if "kvlistValue" in raw:
        kv = raw["kvlistValue"]
        if isinstance(kv, dict) and isinstance(kv.get("values"), list):
            decoded_obj: dict[str, JsonValue] = {}
            for entry in kv["values"]:
                if isinstance(entry, dict) and isinstance(entry.get("key"), str):
                    decoded_obj[entry["key"]] = _decode_any_value(entry.get("value"))
            return decoded_obj
        return {}
    return None


def _coerce_attribute_value(val: JsonValue) -> AttributeValue:
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, list):
        scalars: list[JsonScalar] = [
            item
            if (item is None or isinstance(item, (str, int, float, bool)))
            else json.dumps(item)
            for item in val
        ]
        return scalars
    return dict(val)


def _decode_attributes(pairs: list[OTLPKeyValue]) -> dict[str, AttributeValue]:
    out: dict[str, AttributeValue] = {}
    for pair in pairs:
        out[pair.key] = _coerce_attribute_value(_decode_any_value(pair.value))
    return out


def _first_non_empty_str(attrs: dict[str, AttributeValue], *keys: str) -> str | None:
    for key in keys:
        val = attrs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _first_non_neg_int(attrs: dict[str, AttributeValue], *keys: str) -> int | None:
    for key in keys:
        val = attrs.get(key)
        if isinstance(val, bool):
            continue
        if isinstance(val, int) and val >= 0:
            return val
        if isinstance(val, float) and val >= 0:
            return int(val)
        if isinstance(val, str) and val.strip():
            try:
                parsed = int(val.strip())
                if parsed >= 0:
                    return parsed
            except ValueError:
                continue
    return None


def _first_non_neg_float(attrs: dict[str, AttributeValue], *keys: str) -> float | None:
    for key in keys:
        val = attrs.get(key)
        if isinstance(val, bool):
            continue
        if isinstance(val, (int, float)) and float(val) >= 0.0:
            return float(val)
        if isinstance(val, str) and val.strip():
            try:
                parsed = float(val.strip())
                if parsed >= 0.0:
                    return parsed
            except ValueError:
                continue
    return None


def _decode_payload_value(
    attrs: dict[str, AttributeValue],
    *,
    primary_key: str,
    mime_key: str,
    fallback_keys: tuple[str, ...],
) -> PayloadValue:
    mime = attrs.get(mime_key)
    for key in (primary_key, *fallback_keys):
        if key not in attrs:
            continue
        raw = attrs[key]
        if raw is None:
            return None
        if isinstance(raw, str) and (
            mime == "application/json" or raw.lstrip().startswith(("{", "["))
        ):
            try:
                parsed: JsonValue = json.loads(raw)
                return parsed
            except ValueError:
                return raw
        if isinstance(raw, (str, int, float, bool, list, dict)):
            return raw  # type: ignore[return-value]
    return None


def _map_span_kind(attrs: dict[str, AttributeValue]) -> SpanKind:
    raw_kind = attrs.get("openinference.span.kind")
    if isinstance(raw_kind, str) and raw_kind.strip():
        mapped = _OPENINFERENCE_KIND_MAP.get(raw_kind.strip().upper())
        if mapped is not None:
            return mapped

    if any(k in attrs for k in ("llm.model_name", "gen_ai.request.model", "gen_ai.system")):
        return SpanKind.LLM
    if any(k in attrs for k in ("tool.name", "tool.parameters")):
        return SpanKind.TOOL
    if any(k.startswith("retriever.") for k in attrs):
        return SpanKind.RETRIEVER
    if any(k.startswith("embedding.") for k in attrs):
        return SpanKind.EMBEDDING
    return SpanKind.CHAIN


def _map_status(
    status: OTLPStatus | None,
    attrs: dict[str, AttributeValue],
    events: list[OTLPEvent],
) -> tuple[ExecutionStatus, ErrorDetail | None]:
    raw_code = status.code if status is not None else 0
    if raw_code in (1, "STATUS_CODE_OK", "OK", "ok"):
        return ExecutionStatus.OK, None
    if raw_code in (2, "STATUS_CODE_ERROR", "ERROR", "error"):
        exc_type: str | None = _first_non_empty_str(attrs, "exception.type", "error.type")
        exc_message: str | None = _first_non_empty_str(attrs, "exception.message")
        exc_stack: str | None = _first_non_empty_str(attrs, "exception.stacktrace")

        for evt in events:
            if evt.name == "exception" or evt.name.endswith(".exception"):
                evt_attrs = _decode_attributes(evt.attributes)
                exc_type = exc_type or _first_non_empty_str(evt_attrs, "exception.type")
                exc_message = exc_message or _first_non_empty_str(evt_attrs, "exception.message")
                exc_stack = exc_stack or _first_non_empty_str(evt_attrs, "exception.stacktrace")
                break

        status_msg = status.message.strip() if status and status.message else None
        resolved_message = exc_message or status_msg or "OTLP span recorded an error status."
        retryable = bool(attrs.get("agentreplay.error.retryable", False))
        return (
            ExecutionStatus.ERROR,
            ErrorDetail(
                type=exc_type or "OTLPError",
                message=resolved_message,
                stacktrace=exc_stack,
                retryable=retryable,
            ),
        )
    return ExecutionStatus.UNSET, None


class OTLPTranslator:
    """Translates OTLP ExportTraceServiceRequest payloads into AgentReplay v1.0 Traces."""

    def translate(
        self,
        payload: ExportTraceServiceRequest,
        *,
        project_id: uuid.UUID,
    ) -> tuple[ContractTrace, ...]:
        """Convert all OTLP resource/scope spans into validated ContractTrace objects."""
        grouped_spans: dict[str, list[ContractSpan]] = {}
        grouped_resource_attrs: dict[str, dict[str, AttributeValue]] = {}
        grouped_session_ids: dict[str, str | None] = {}

        for resource_span in payload.resourceSpans:
            resource_attrs = (
                _decode_attributes(resource_span.resource.attributes)
                if resource_span.resource is not None
                else {}
            )
            if "agentreplay.project_id" in resource_attrs:
                declared_proj = resource_attrs["agentreplay.project_id"]
                if str(declared_proj) != str(project_id):
                    raise TenantMismatchError(
                        message="OTLP resource agentreplay.project_id does not match API key project.",
                        code="tenant_mismatch",
                    )

            for scope_span in resource_span.scopeSpans:
                scope_attrs: dict[str, AttributeValue] = {}
                if scope_span.scope is not None:
                    if scope_span.scope.name:
                        scope_attrs["otel.scope.name"] = scope_span.scope.name
                    if scope_span.scope.version:
                        scope_attrs["otel.scope.version"] = scope_span.scope.version

                for otlp_span in scope_span.spans:
                    trace_uuid = _normalize_trace_uuid(otlp_span.traceId)
                    span_uuid = _normalize_span_uuid(otlp_span.traceId, otlp_span.spanId)

                    parent_span_uuid: str | None = None
                    if (
                        otlp_span.parentSpanId is not None
                        and otlp_span.parentSpanId.strip()
                        and not _ZERO_SPAN_ID_RE.fullmatch(otlp_span.parentSpanId.strip())
                    ):
                        parent_span_uuid = _normalize_span_uuid(
                            otlp_span.traceId,
                            otlp_span.parentSpanId,
                        )

                    span_attrs = _decode_attributes(otlp_span.attributes)
                    for k, v in scope_attrs.items():
                        span_attrs.setdefault(k, v)
                    span_attrs.setdefault("otel.trace_id", otlp_span.traceId)
                    span_attrs.setdefault("otel.span_id", otlp_span.spanId)
                    if otlp_span.parentSpanId and not _ZERO_SPAN_ID_RE.fullmatch(
                        otlp_span.parentSpanId.strip()
                    ):
                        span_attrs.setdefault("otel.parent_span_id", otlp_span.parentSpanId)

                    kind = _map_span_kind(span_attrs)
                    span_attrs.setdefault("openinference.span.kind", kind.value.upper())

                    provider = _first_non_empty_str(
                        span_attrs,
                        "llm.provider",
                        "gen_ai.system",
                        "tool.provider",
                    )
                    model = _first_non_empty_str(
                        span_attrs,
                        "llm.model_name",
                        "gen_ai.request.model",
                        "gen_ai.response.model",
                    )

                    prompt_tokens = _first_non_neg_int(
                        span_attrs,
                        "llm.token_count.prompt",
                        "gen_ai.usage.input_tokens",
                        "gen_ai.usage.prompt_tokens",
                    )
                    completion_tokens = _first_non_neg_int(
                        span_attrs,
                        "llm.token_count.completion",
                        "gen_ai.usage.output_tokens",
                        "gen_ai.usage.completion_tokens",
                    )
                    total_tokens = _first_non_neg_int(
                        span_attrs,
                        "llm.token_count.total",
                        "gen_ai.usage.total_tokens",
                    )
                    cost_usd = _first_non_neg_float(
                        span_attrs,
                        "llm.cost.total",
                        "gen_ai.usage.cost",
                    )

                    usage: TokenUsage | None = None
                    if (
                        prompt_tokens is not None
                        or completion_tokens is not None
                        or total_tokens is not None
                    ):
                        p_tok = prompt_tokens or 0
                        c_tok = completion_tokens or 0
                        t_tok = total_tokens if total_tokens is not None else (p_tok + c_tok)
                        usage = TokenUsage(
                            input_tokens=p_tok,
                            output_tokens=c_tok,
                            total_tokens=t_tok,
                            estimated_cost_usd=cost_usd,
                        )

                    started_iso, start_ns = _nano_to_utc_iso(otlp_span.startTimeUnixNano)
                    ended_iso: str | None = None
                    duration_ms: float | None = None
                    if otlp_span.endTimeUnixNano is not None:
                        ended_iso, end_ns = _nano_to_utc_iso(otlp_span.endTimeUnixNano)
                        if end_ns >= start_ns:
                            duration_ms = round((end_ns - start_ns) / 1_000_000.0, 3)
                        else:
                            duration_ms = 0.0

                    span_status, error_detail = _map_status(
                        otlp_span.status,
                        span_attrs,
                        otlp_span.events,
                    )

                    input_payload = _decode_payload_value(
                        span_attrs,
                        primary_key="input.value",
                        mime_key="input.mime_type",
                        fallback_keys=("tool.parameters", "llm.prompts"),
                    )
                    output_payload = _decode_payload_value(
                        span_attrs,
                        primary_key="output.value",
                        mime_key="output.mime_type",
                        fallback_keys=("llm.output_messages",),
                    )

                    contract_events: list[ContractEvent] = []
                    for idx, otlp_event in enumerate(otlp_span.events):
                        evt_iso, _ = _nano_to_utc_iso(otlp_event.timeUnixNano)
                        evt_attrs = _decode_attributes(otlp_event.attributes)
                        evt_id = _deterministic_uuid4(
                            f"agentreplay:otlp:event:{trace_uuid}:{span_uuid}:{idx}:{otlp_event.name}:{evt_iso}"
                        )
                        evt_payload: PayloadValue = evt_attrs or None  # type: ignore[assignment]
                        contract_events.append(
                            ContractEvent(
                                event_id=evt_id,
                                span_id=span_uuid,
                                event_type=otlp_event.name or "otel.event",
                                timestamp=evt_iso,
                                payload=evt_payload,
                                attributes=evt_attrs,
                            )
                        )

                    contract_span = ContractSpan(
                        span_id=span_uuid,
                        trace_id=trace_uuid,
                        parent_span_id=parent_span_uuid,
                        kind=kind,
                        name=otlp_span.name or "unnamed_span",
                        status=span_status,
                        started_at=started_iso,
                        ended_at=ended_iso,
                        duration_ms=duration_ms,
                        attributes=span_attrs,
                        provider=provider,
                        model=model,
                        usage=usage,
                        input=input_payload,
                        output=output_payload,
                        error=error_detail,
                        events=tuple(contract_events),
                        replay_provenance=ReplayProvenance(
                            dependency_source=DependencySource.RECORDED,
                            source_span_id=None,
                        ),
                    )

                    grouped_spans.setdefault(trace_uuid, []).append(contract_span)
                    merged_resource = grouped_resource_attrs.setdefault(trace_uuid, {})
                    merged_resource.update(resource_attrs)

                    raw_session = _first_non_empty_str(
                        span_attrs,
                        "session.id",
                        "openinference.session.id",
                    ) or _first_non_empty_str(
                        resource_attrs,
                        "session.id",
                        "openinference.session.id",
                    )
                    if raw_session is not None and trace_uuid not in grouped_session_ids:
                        grouped_session_ids[trace_uuid] = _normalize_optional_uuid(
                            raw_session,
                            namespace="session",
                        )

        if not grouped_spans:
            raise OTLPTranslationError("OTLP ExportTraceServiceRequest contained zero spans.")

        traces: list[ContractTrace] = []
        for trace_uuid, spans in grouped_spans.items():
            spans_sorted = sorted(spans, key=lambda s: s.started_at)
            root_candidates = [s for s in spans_sorted if s.parent_span_id is None]
            root_span = root_candidates[0] if root_candidates else spans_sorted[0]

            has_error = any(s.status == ExecutionStatus.ERROR for s in spans_sorted)
            trace_status = ExecutionStatus.ERROR if has_error else root_span.status
            ended_times = [s.ended_at for s in spans_sorted if s.ended_at is not None]
            trace_ended_at = max(ended_times) if ended_times else None

            traces.append(
                ContractTrace(
                    schema_version=SCHEMA_VERSION,
                    trace_id=trace_uuid,
                    project_id=str(project_id),
                    session_id=grouped_session_ids.get(trace_uuid),
                    status=trace_status,
                    started_at=spans_sorted[0].started_at,
                    ended_at=trace_ended_at,
                    root_span_id=root_span.span_id,
                    spans=tuple(spans_sorted),
                    resource_attributes=grouped_resource_attrs.get(trace_uuid, {}),
                    redaction_summary=RedactionSummary(
                        redacted=False,
                        fields_redacted=0,
                        rules_applied=(),
                        strategy="otlp_ingest_v1",
                    ),
                )
            )

        return tuple(traces)
