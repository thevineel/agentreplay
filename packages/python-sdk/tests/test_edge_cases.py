"""Targeted edge-case unit tests covering client, context, span, exporter, and recorder."""

from __future__ import annotations

import logging
import time
import weakref
from pathlib import Path
from typing import cast

import httpx
import pytest

from agentreplay import (
    AgentReplay,
    BaseExporter,
    BatchRecorder,
    CompositeExporter,
    ConfigurationError,
    ExecutionStatus,
    ExportResult,
    HTTPBatchExporter,
    InMemoryTraceSink,
    LocalJSONLExporter,
    configure,
    get_default_client,
    trace,
)
from agentreplay.context import (
    ContextTokens,
    exit_span_context,
    get_current_active_span_obj,
    normalize_optional_uuid,
    normalize_project_id,
)
from agentreplay.recorder import _atexit_shutdown_core


def test_context_and_span_edge_cases() -> None:
    valid_uuid = "01940f2a-1111-7000-8000-000000000001"
    assert normalize_project_id(valid_uuid) == valid_uuid
    assert normalize_project_id(None) == normalize_project_id("default")
    assert normalize_optional_uuid(None) is None
    assert normalize_optional_uuid("   ") is None
    assert normalize_optional_uuid(valid_uuid) == valid_uuid

    # Cross-context exit_span_context does not raise even with mismatched token.
    exit_span_context(ContextTokens(suppressed=False))

    sink = InMemoryTraceSink()
    client = AgentReplay(project=valid_uuid, sink=sink)
    with client.start_as_current_span("root", kind="agent") as sp:
        assert get_current_active_span_obj() is sp
        assert sp.ended_at is None
        assert bool(sp.is_ended) is False
        sp.set_attribute("", "ignored")
        sp.set_attribute("llm.provider", "anthropic")
        sp.set_attribute("llm.model_name", "claude-sonnet-4")
        sp.end("error")
        # Calling end() a second time is idempotent.
        sp.end("ok")
        assert bool(sp.is_ended) is True

    assert len(sink.spans) == 1
    assert sink.spans[0]["ended_at"] is not None
    assert sink.spans[0]["status"] == ExecutionStatus.ERROR.value
    assert sink.spans[0]["provider"] == "anthropic"
    assert sink.spans[0]["model"] == "claude-sonnet-4"


def test_decorator_and_default_client_edge_cases() -> None:
    sink1 = InMemoryTraceSink()
    sink2 = InMemoryTraceSink()
    c1 = configure(project="p1", sink=sink1)
    assert get_default_client() is c1
    c2 = configure(project="p2", sink=sink2)
    assert get_default_client() is c2

    @trace(name="custom_fn", kind="tool")
    def combine(*args: int, **kwargs: int) -> int:
        return sum(args) + sum(kwargs.values())

    assert combine(1, 2, c=3) == 6
    assert len(sink2.spans) == 1
    assert sink2.spans[0]["name"] == "custom_fn"


def test_exporter_validation_and_error_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # LocalJSONLExporter empty batch & write failure
    local = LocalJSONLExporter(output_dir=tmp_path / "local")
    assert local.export([]) == ExportResult(success=True, exported_count=0)

    def _raise_mkdir(*args: object, **kwargs: object) -> None:
        _ = (args, kwargs)
        raise OSError("disk full")

    monkeypatch.setattr(Path, "mkdir", _raise_mkdir)
    fail_local = local.export([{"trace_id": "t1"}])
    assert fail_local.success is False
    assert "OSError" in (fail_local.error or "")
    local.shutdown()

    # HTTPBatchExporter validation errors
    with pytest.raises(ConfigurationError):
        HTTPBatchExporter(endpoint="", api_key="k")
    with pytest.raises(ConfigurationError):
        HTTPBatchExporter(endpoint="https://example.com", api_key="")
    with pytest.raises(ConfigurationError):
        HTTPBatchExporter(endpoint="https://example.com", api_key="k", max_retries=-1)
    with pytest.raises(ConfigurationError):
        HTTPBatchExporter(
            endpoint="https://example.com",
            api_key="k",
            circuit_failure_threshold=0,
        )

    def unexpected_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        raise ValueError("unexpected transport bug")

    http_exp = HTTPBatchExporter(
        endpoint="https://ingest.example.com",
        api_key="-".join(("sk", "test", "edge_999")),
        transport=httpx.MockTransport(unexpected_handler),
        sleep_fn=lambda _: None,
    )
    assert http_exp.export([]) == ExportResult(success=True, exported_count=0)
    unexpected_res = http_exp.export([{"trace_id": "t1"}])
    assert unexpected_res.success is False
    assert unexpected_res.retryable is False
    assert "ValueError" in (unexpected_res.error or "")

    http_exp.shutdown()
    # Idempotent shutdown and export after shutdown
    http_exp.shutdown()
    after_close = http_exp.export([{"trace_id": "t1"}])
    assert after_close.success is False
    assert "shut down" in (after_close.error or "")

    # CompositeExporter validation & empty batch & child shutdown error
    with pytest.raises(ConfigurationError):
        CompositeExporter([])

    class _BadShutdownExporter(BaseExporter):
        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            return ExportResult(
                success=False, exported_count=0, failed_count=len(batch), error="bad"
            )

        def shutdown(self) -> None:
            raise RuntimeError("shutdown boom")

    comp = CompositeExporter([_BadShutdownExporter()])
    assert comp.export([]) == ExportResult(success=True, exported_count=0)
    bad_comp = comp.export([{"trace_id": "t1"}])
    assert bad_comp.success is False
    assert bad_comp.error == "bad"
    comp.shutdown()


def test_recorder_validation_timer_flush_and_failure_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    dummy = LocalJSONLExporter()
    with pytest.raises(ConfigurationError):
        BatchRecorder(dummy, batch_size=0, register_atexit=False)
    with pytest.raises(ConfigurationError):
        BatchRecorder(dummy, flush_interval_s=0.0, register_atexit=False)
    with pytest.raises(ConfigurationError):
        BatchRecorder(dummy, max_queue_size=0, register_atexit=False)
    with pytest.raises(ConfigurationError):
        BatchRecorder(dummy, overflow_policy=cast(object, "invalid"), register_atexit=False)  # type: ignore[arg-type]

    class _FlakyExporter(BaseExporter):
        def __init__(self) -> None:
            self.calls = 0

        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            self.calls += 1
            if self.calls == 1:
                return ExportResult(
                    success=False, exported_count=0, failed_count=len(batch), error="fail"
                )
            if self.calls == 2:
                raise RuntimeError("unhandled export error")
            return ExportResult(success=True, exported_count=len(batch))

        def shutdown(self) -> None:
            raise RuntimeError("exporter shutdown fail")

    recorder = BatchRecorder(
        _FlakyExporter(),
        batch_size=10,
        flush_interval_s=0.03,
        max_queue_size=10,
        register_atexit=True,
    )
    # Trigger timer-based flush (call 1 fails cleanly)
    assert recorder.enqueue({"trace_id": "t-timer"}) is True
    time.sleep(0.08)
    assert recorder.stats.failed == 1

    # Call 2 raises unhandled exception in export()
    assert recorder.enqueue({"trace_id": "t-exc"}) is True
    assert recorder.flush(timeout_s=1.0) is True
    assert recorder.stats.failed == 2

    # Trigger _atexit_shutdown_core manually with weakref
    with caplog.at_level(logging.ERROR, logger="agentreplay"):
        _atexit_shutdown_core(weakref.ref(recorder._core))

    # Idempotent shutdown and enqueue/flush after close
    recorder.shutdown(timeout_s=1.0)
    assert recorder.enqueue({"trace_id": "t-after"}) is False
    assert recorder.flush(timeout_s=0.1) is True
