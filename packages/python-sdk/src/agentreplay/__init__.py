"""AgentReplay Python SDK — observability and deterministic replay tracing."""

from agentreplay.client import AgentReplay, configure, get_default_client
from agentreplay.context import (
    TraceContext,
    get_current_span_id,
    get_current_trace_id,
    get_span_stack,
    get_trace_context,
    is_tracing_suppressed,
    suppress_tracing,
)
from agentreplay.decorators import TraceDecorator, trace
from agentreplay.exceptions import AgentReplayError, ConfigurationError
from agentreplay.exporter import (
    BaseExporter,
    CompositeExporter,
    ExportResult,
    HTTPBatchExporter,
    LocalJSONLExporter,
)
from agentreplay.reader import (
    TraceValidationError,
    format_trace_tree,
    load_trace_jsonl,
    load_traces_jsonl,
)
from agentreplay.recorder import BatchRecorder, OverflowPolicy, RecorderStats
from agentreplay.redaction import RedactionConfig, RedactionStats, Redactor
from agentreplay.span import Span
from agentreplay.tracer import InMemoryTraceSink, Tracer, TraceSink
from agentreplay_contracts.models import DependencySource, ExecutionStatus, SpanKind

__all__ = [
    "AgentReplay",
    "AgentReplayError",
    "BaseExporter",
    "BatchRecorder",
    "CompositeExporter",
    "ConfigurationError",
    "DependencySource",
    "ExecutionStatus",
    "ExportResult",
    "HTTPBatchExporter",
    "InMemoryTraceSink",
    "LocalJSONLExporter",
    "OverflowPolicy",
    "RecorderStats",
    "RedactionConfig",
    "RedactionStats",
    "Redactor",
    "Span",
    "SpanKind",
    "TraceContext",
    "TraceDecorator",
    "TraceSink",
    "TraceValidationError",
    "Tracer",
    "configure",
    "format_trace_tree",
    "get_current_span_id",
    "get_current_trace_id",
    "get_default_client",
    "get_span_stack",
    "get_trace_context",
    "is_tracing_suppressed",
    "load_trace_jsonl",
    "load_traces_jsonl",
    "suppress_tracing",
    "trace",
]
