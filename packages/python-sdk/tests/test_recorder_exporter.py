"""Comprehensive tests for BatchRecorder, Exporters, and anti-recursion suppression."""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import threading
import time
import uuid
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
    ExportResult,
    HTTPBatchExporter,
    InMemoryTraceSink,
    LocalJSONLExporter,
    SpanKind,
    is_tracing_suppressed,
    suppress_tracing,
)
from agentreplay_contracts.validator import validate_document


def _sample_trace(trace_id: str = "01940f2a-3333-7000-8000-000000000003") -> dict[str, object]:
    """Produce a schema-valid redacted trace dict using AgentReplay + InMemoryTraceSink."""
    sink = InMemoryTraceSink()
    client = AgentReplay(project="exporter-fixture", sink=sink)
    with client.start_as_current_span("root_op", kind=SpanKind.AGENT, input_data={"q": "hi"}) as sp:
        sp.set_output({"a": "ok"})
    trace_dict = sink.traces[0]
    trace_dict["trace_id"] = trace_id
    spans = cast(list[dict[str, object]], trace_dict["spans"])
    spans[0]["trace_id"] = trace_id
    return trace_dict


def test_local_jsonl_exporter_writes_schema_valid_lines_and_sanitizes_paths(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "nested" / "traces"
    exporter = LocalJSONLExporter(output_dir=out_dir)

    trace_a = _sample_trace("01940f2a-3333-7000-8000-000000000101")
    trace_b = _sample_trace("01940f2a-3333-7000-8000-000000000102")
    traversal_trace: dict[str, object] = {"trace_id": "../../etc/passwd", "note": "safe"}

    res = exporter.export([trace_a, trace_b, traversal_trace])
    assert res.success is True
    assert res.exported_count == 3

    file_a = out_dir / "01940f2a-3333-7000-8000-000000000101.jsonl"
    file_b = out_dir / "01940f2a-3333-7000-8000-000000000102.jsonl"
    assert file_a.is_file()
    assert file_b.is_file()
    assert (out_dir / "passwd.jsonl").is_file()

    # Append second line to file_a and confirm valid JSONL format & schema compliance.
    res2 = exporter.export([trace_a])
    assert res2.success is True
    lines = file_a.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for raw_line in lines:
        parsed = json.loads(raw_line)
        js_errors, py_errors = validate_document("trace.schema.json", parsed)
        assert js_errors == ()
        assert py_errors == ()

    exporter.shutdown()
    closed_res = exporter.export([trace_a])
    assert closed_res.success is False


def test_http_batch_exporter_success_headers_and_idempotency_key() -> None:
    captured_requests: list[httpx.Request] = []
    captured_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        captured_bodies.append(cast(dict[str, object], json.loads(request.content.decode("utf-8"))))
        return httpx.Response(202, json={"accepted": 1})

    api_key = "-".join(("sk", "test", "http_exporter_key_12345"))
    exporter = HTTPBatchExporter(
        endpoint="https://ingest.agentreplay.local/",
        api_key=api_key,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    trace = _sample_trace()
    result = exporter.export([trace])
    assert result.success is True
    assert result.exported_count == 1
    assert result.status_code == 202

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert str(req.url) == "https://ingest.agentreplay.local/api/v1/traces/batch"
    assert req.headers["Authorization"] == f"Bearer {api_key}"
    assert req.headers["Content-Type"] == "application/json"
    idem_key = req.headers["Idempotency-Key"]
    uuid.UUID(idem_key)

    assert captured_bodies[0]["schema_version"] == "1.0"
    assert len(cast(list[object], captured_bodies[0]["traces"])) == 1
    exporter.shutdown()


def test_http_batch_exporter_retries_transient_with_same_idempotency_key() -> None:
    attempts = 0
    seen_keys: list[str] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_keys.append(request.headers["Idempotency-Key"])
        if attempts == 1:
            raise httpx.ReadTimeout("Simulated read timeout", request=request)
        if attempts == 2:
            return httpx.Response(503, text="Service Unavailable")
        if attempts == 3:
            return httpx.Response(429, text="Rate Limited")
        return httpx.Response(200, json={"ok": True})

    exporter = HTTPBatchExporter(
        endpoint="https://ingest.agentreplay.local",
        api_key="-".join(("sk", "test", "retry_key_999")),
        max_retries=4,
        base_delay_s=0.1,
        max_delay_s=1.0,
        transport=httpx.MockTransport(handler),
        sleep_fn=sleeps.append,
    )

    result = exporter.export([_sample_trace()])
    assert result.success is True
    assert attempts == 4
    assert len(seen_keys) == 4
    assert len(set(seen_keys)) == 1  # Same Idempotency-Key across every retry
    assert len(sleeps) == 3
    assert all(0.0 < s <= 1.0 for s in sleeps)
    exporter.shutdown()


def test_http_batch_exporter_does_not_retry_client_4xx() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        _ = request
        nonlocal attempts
        attempts += 1
        return httpx.Response(400, json={"error": "bad payload"})

    exporter = HTTPBatchExporter(
        endpoint="https://ingest.agentreplay.local",
        api_key="-".join(("sk", "test", "400_key_999")),
        max_retries=3,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    result = exporter.export([_sample_trace()])
    assert result.success is False
    assert result.status_code == 400
    assert result.retryable is False
    assert attempts == 1
    assert exporter.circuit_open is False
    exporter.shutdown()


def test_http_batch_exporter_circuit_breaker_and_local_fallback(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts = 0
    fail_mode = True

    def handler(request: httpx.Request) -> httpx.Response:
        _ = request
        nonlocal attempts
        attempts += 1
        if fail_mode:
            return httpx.Response(503, text="Down")
        return httpx.Response(200, json={"ok": True})

    exporter = HTTPBatchExporter(
        endpoint="https://ingest.agentreplay.local",
        api_key="-".join(("sk", "test", "cb_key_999")),
        max_retries=0,
        circuit_failure_threshold=2,
        circuit_cooldown_s=0.15,
        fallback_to_local=True,
        fallback_dir=tmp_path / "fallback",
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    with caplog.at_level(logging.WARNING, logger="agentreplay"):
        r1 = exporter.export([_sample_trace("01940f2a-3333-7000-8000-000000000201")])
        r2 = exporter.export([_sample_trace("01940f2a-3333-7000-8000-000000000202")])
        assert r1.success is False and r1.fallback_used is True
        assert r2.success is False and r2.fallback_used is True
        assert bool(exporter.circuit_open) is True
        assert attempts == 2

        # While circuit is open, endpoint must NOT be called.
        r3 = exporter.export([_sample_trace("01940f2a-3333-7000-8000-000000000203")])
        assert r3.success is False
        assert r3.fallback_used is True
        assert "Circuit breaker open" in (r3.error or "")
        assert attempts == 2

    cb_warnings = [rec for rec in caplog.records if "circuit breaker opened" in rec.message]
    assert len(cb_warnings) == 1

    # Fallback JSONL files were persisted for all 3 failed exports.
    assert (tmp_path / "fallback" / "01940f2a-3333-7000-8000-000000000201.jsonl").is_file()
    assert (tmp_path / "fallback" / "01940f2a-3333-7000-8000-000000000203.jsonl").is_file()

    # Wait for cooldown and verify automatic half-open recovery.
    time.sleep(0.2)
    fail_mode = False
    r4 = exporter.export([_sample_trace("01940f2a-3333-7000-8000-000000000204")])
    assert r4.success is True
    assert bool(exporter.circuit_open) is False
    assert attempts == 3
    exporter.shutdown()


def test_composite_exporter_fans_out_and_isolates_failures(tmp_path: Path) -> None:
    local = LocalJSONLExporter(output_dir=tmp_path / "comp")

    class _FailingExporter(BaseExporter):
        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            _ = batch
            raise RuntimeError("boom")

    composite = CompositeExporter([local, _FailingExporter()])
    res = composite.export([_sample_trace()])
    assert res.success is False
    assert "RuntimeError: boom" in (res.error or "")
    assert (tmp_path / "comp" / "01940f2a-3333-7000-8000-000000000003.jsonl").is_file()
    composite.shutdown()


def test_batch_recorder_overflow_policies_drop_newest_and_drop_oldest() -> None:
    gate = threading.Event()
    exported_ids: list[str] = []

    class _BlockedExporter(BaseExporter):
        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            gate.wait(timeout=2.0)
            for item in batch:
                exported_ids.append(str(item["trace_id"]))
            return ExportResult(success=True, exported_count=len(batch))

    # 1. drop_newest: hold worker on item 0, fill queue with 3, drop remaining 6.
    recorder_newest = BatchRecorder(
        _BlockedExporter(),
        batch_size=1,
        flush_interval_s=0.05,
        max_queue_size=3,
        overflow_policy="drop_newest",
        register_atexit=False,
    )
    assert recorder_newest.enqueue({"trace_id": "t-0"}) is True
    # Wait briefly so worker pops t-0 and blocks on gate.
    time.sleep(0.05)
    for i in range(1, 10):
        recorder_newest.enqueue({"trace_id": f"t-{i}"})

    gate.set()
    assert recorder_newest.flush(timeout_s=3.0) is True
    recorder_newest.shutdown(timeout_s=3.0)

    stats_newest = recorder_newest.stats
    assert stats_newest.enqueued == 4
    assert stats_newest.dropped == 6
    assert stats_newest.exported == 4
    assert stats_newest.failed == 0
    assert exported_ids == ["t-0", "t-1", "t-2", "t-3"]

    # 2. drop_oldest: hold worker on item 0, enqueue 1..6 into size-3 queue -> keeps 4, 5, 6.
    gate.clear()
    oldest_exported: list[str] = []

    class _BlockedOldestExporter(BaseExporter):
        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            gate.wait(timeout=2.0)
            for item in batch:
                oldest_exported.append(str(item["trace_id"]))
            return ExportResult(success=True, exported_count=len(batch))

    recorder_oldest = BatchRecorder(
        _BlockedOldestExporter(),
        batch_size=1,
        flush_interval_s=0.05,
        max_queue_size=3,
        overflow_policy="drop_oldest",
        register_atexit=False,
    )
    recorder_oldest.enqueue({"trace_id": "o-0"})
    time.sleep(0.05)
    for i in range(1, 7):
        assert recorder_oldest.enqueue({"trace_id": f"o-{i}"}) is True

    gate.set()
    assert recorder_oldest.flush(timeout_s=3.0) is True
    recorder_oldest.shutdown(timeout_s=3.0)

    stats_oldest = recorder_oldest.stats
    assert stats_oldest.dropped == 3
    assert stats_oldest.exported == 4
    assert oldest_exported == ["o-0", "o-4", "o-5", "o-6"]


def test_suppress_tracing_prevents_recursive_spans() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="anti-recursion", sink=sink)

    class _RecursiveExporter(BaseExporter):
        def export(self, batch: list[dict[str, object]]) -> ExportResult:
            assert is_tracing_suppressed() is True
            # Attempt to open a span inside export() — must be completely ignored.
            with client.start_as_current_span("recursive_http_post", kind=SpanKind.TOOL) as sp:
                sp.set_attribute("url", "https://api.example.com")
                sp.set_output({"ok": True})
            return ExportResult(success=True, exported_count=len(batch))

    recorder = BatchRecorder(_RecursiveExporter(), batch_size=1, register_atexit=False)
    assert is_tracing_suppressed() is False
    recorder.enqueue(_sample_trace())
    assert recorder.flush(timeout_s=2.0) is True
    recorder.shutdown(timeout_s=2.0)

    # Zero recursive spans recorded.
    assert len(sink.spans) == 0
    assert len(sink.traces) == 0

    # Also test direct suppress_tracing() around an active user trace.
    with client.start_as_current_span("outer_agent", kind=SpanKind.AGENT) as outer:
        with suppress_tracing():
            assert is_tracing_suppressed() is True
            with client.start_as_current_span("suppressed_child") as suppressed_child:
                assert suppressed_child.is_recording is False
        assert is_tracing_suppressed() is False
        outer.set_output({"done": True})

    assert len(sink.spans) == 1
    assert sink.spans[0]["name"] == "outer_agent"


async def test_client_context_managers_local_and_http_wiring_and_no_thread_leaks(
    tmp_path: Path,
) -> None:
    # 1. local_mode=True sync context manager writes valid JSONL on exit.
    local_dir = tmp_path / "client_local"
    with AgentReplay(
        project="local-ctx",
        local_mode=True,
        output_dir=local_dir,
        batch_size=10,
        flush_interval_s=5.0,
    ) as client:
        with client.start_as_current_span("work", kind=SpanKind.AGENT) as sp:
            trace_id = sp.trace_id
            sp.set_output({"status": "done"})
        assert client.recorder is not None

    jsonl_path = local_dir / f"{trace_id}.jsonl"
    assert jsonl_path.is_file()
    parsed = json.loads(jsonl_path.read_text(encoding="utf-8").strip())
    js_errors, py_errors = validate_document("trace.schema.json", parsed)
    assert js_errors == ()
    assert py_errors == ()

    # 2. local_mode=False requires endpoint and api_key.
    with pytest.raises(ConfigurationError):
        AgentReplay(local_mode=False)

    # 3. async with AgentReplay(..., local_mode=False) routes to HTTPBatchExporter via recorder.
    received_batches: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received_batches.append(
            cast(dict[str, object], json.loads(request.content.decode("utf-8")))
        )
        return httpx.Response(200, json={"ok": True})

    http_exporter = HTTPBatchExporter(
        endpoint="https://api.agentreplay.local",
        api_key="-".join(("sk", "test", "client_wiring_123")),
        transport=httpx.MockTransport(handler),
    )
    async with (
        AgentReplay(
            project="remote-ctx",
            local_mode=False,
            exporter=http_exporter,
            batch_size=1,
        ) as async_client,
        async_client.start_as_current_span("async_work", kind=SpanKind.LLM) as sp,
    ):
        sp.set_usage(10, 5)

    assert len(received_batches) == 1
    assert async_client.recorder is not None
    assert async_client.recorder.stats.exported == 1

    # 4. Discarded client without explicit shutdown can be GC'd and stops its worker thread.
    discarded = AgentReplay(project="gc-client", output_dir=tmp_path / "gc")
    weak_client = weakref.ref(discarded)
    del discarded
    gc.collect()
    assert weak_client() is None

    await asyncio.sleep(0.05)
    live_recorder_threads = [
        t for t in threading.enumerate() if t.name == "agentreplay-batch-recorder" and t.is_alive()
    ]
    assert live_recorder_threads == []
