"""Unit tests for AgentReplay core Python tracing SDK."""

from __future__ import annotations

import asyncio
import inspect
from concurrent.futures import ThreadPoolExecutor
from typing import cast

import pytest

from agentreplay import (
    AgentReplay,
    ConfigurationError,
    ExecutionStatus,
    InMemoryTraceSink,
    SpanKind,
    configure,
    get_current_span_id,
    get_current_trace_id,
    get_span_stack,
    get_trace_context,
    trace,
)
from agentreplay_contracts.validator import validate_document


class _SampleUserError(RuntimeError):
    """Custom exception raised by simulated user agent code."""


class _FailingSink:
    """Test sink whose callbacks intentionally fail to verify host isolation."""

    def on_span_end(self, span_data: dict[str, object]) -> None:
        _ = span_data
        raise OSError("Simulated network failure on span export")

    def on_trace_end(self, trace_data: dict[str, object]) -> None:
        _ = trace_data
        raise OSError("Simulated network failure on trace export")

    def flush(self) -> None:
        raise OSError("Simulated flush failure")

    def shutdown(self) -> None:
        raise OSError("Simulated shutdown failure")


def test_sync_parent_child_nesting_and_context_cleanup() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="support-agent", sink=sink)

    assert get_current_trace_id() is None
    assert get_current_span_id() is None
    assert get_span_stack() == ()
    assert get_trace_context() is None

    @client.trace(kind=SpanKind.TOOL, name="lookup_customer")
    def lookup_customer(order_id: str) -> dict[str, str]:
        """Fetch customer details by order ID."""
        assert get_current_trace_id() is not None
        assert len(get_span_stack()) == 3
        return {"order_id": order_id, "tier": "pro"}

    with client.start_as_current_span(
        "support_workflow",
        kind=SpanKind.AGENT,
        input_data={"ticket": "TKT-101"},
        session_id="session-abc",
    ) as root_span:
        root_trace_id = get_current_trace_id()
        assert root_trace_id == root_span.trace_id
        assert get_span_stack() == (root_span.span_id,)

        with client.start_as_current_span(
            "plan_step",
            kind=SpanKind.LLM,
            provider="openai",
            model="gpt-4.1-mini",
        ) as llm_span:
            assert get_current_trace_id() == root_trace_id
            assert llm_span.parent_span_id == root_span.span_id
            assert get_span_stack() == (root_span.span_id, llm_span.span_id)
            llm_span.set_usage(120, 45, cost_usd=0.00018)
            llm_span.add_event("llm.decision", {"next_tool": "lookup_customer"})

            tool_result = lookup_customer("ORD-42")
            assert tool_result == {"order_id": "ORD-42", "tier": "pro"}
            llm_span.set_output({"tool_result": tool_result})

        assert get_current_span_id() == root_span.span_id
        assert get_span_stack() == (root_span.span_id,)
        root_span.set_output({"resolved": True})

    # Contextvars must reset completely after root span exits.
    assert get_current_trace_id() is None
    assert get_current_span_id() is None
    assert get_span_stack() == ()
    assert get_trace_context() is None

    # Signature and docstring must be preserved by @client.trace.
    assert lookup_customer.__name__ == "lookup_customer"
    assert lookup_customer.__doc__ == "Fetch customer details by order ID."
    assert list(inspect.signature(lookup_customer).parameters) == ["order_id"]

    assert len(sink.spans) == 3
    assert len(sink.traces) == 1

    tool_span_data, llm_span_data, root_span_data = sink.spans
    assert tool_span_data["name"] == "lookup_customer"
    assert tool_span_data["parent_span_id"] == llm_span_data["span_id"]
    assert llm_span_data["parent_span_id"] == root_span_data["span_id"]
    assert root_span_data["parent_span_id"] is None
    assert llm_span_data["trace_id"] == root_trace_id
    assert tool_span_data["trace_id"] == root_trace_id

    # Validate against packages/contracts JSON Schema + Pydantic v2 models.
    for span_dict in sink.spans:
        js_errors, py_errors = validate_document("span.schema.json", span_dict)
        assert js_errors == ()
        assert py_errors == ()

    js_errors, py_errors = validate_document("trace.schema.json", sink.traces[0])
    assert js_errors == ()
    assert py_errors == ()


async def test_async_parent_child_nesting_and_decorator() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="async-agent", sink=sink)

    @client.trace(kind=SpanKind.LLM, name="async_llm_call")
    async def run_llm(prompt: str) -> str:
        """Execute an async LLM step."""
        await asyncio.sleep(0.002)
        with client.start_as_current_span("nested_retriever", kind=SpanKind.RETRIEVER) as ret:
            ret.set_input({"query": prompt})
            ret.set_output({"docs": 2})
        return f"reply:{prompt}"

    async with client.start_as_current_span("async_root", kind=SpanKind.AGENT) as root:
        root.set_attribute("custom.env", "test")
        output = await run_llm("refund status")
        root.set_output(output)

    assert output == "reply:refund status"
    assert inspect.iscoroutinefunction(run_llm)
    assert run_llm.__name__ == "run_llm"
    assert get_current_trace_id() is None
    assert get_span_stack() == ()

    assert len(sink.spans) == 3
    assert len(sink.traces) == 1

    ret_span, llm_span, root_span = sink.spans
    assert ret_span["parent_span_id"] == llm_span["span_id"]
    assert llm_span["parent_span_id"] == root_span["span_id"]
    assert root_span["parent_span_id"] is None
    assert str(root_span["started_at"]).endswith("Z")
    assert str(root_span["ended_at"]).endswith("Z")
    assert cast(float, root_span["duration_ms"]) >= 0.0

    js_errors, py_errors = validate_document("trace.schema.json", sink.traces[0])
    assert js_errors == ()
    assert py_errors == ()


async def test_asyncio_gather_20_concurrent_tasks_have_zero_cross_contamination() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="concurrency-suite", sink=sink)

    async def run_branch(branch_idx: int) -> tuple[str, str, str]:
        async with client.start_as_current_span(
            f"branch_root_{branch_idx}",
            kind=SpanKind.AGENT,
            input_data={"branch": branch_idx},
        ) as branch_root:
            await asyncio.sleep(0.003 if branch_idx % 2 == 0 else 0.001)
            observed_trace = get_current_trace_id()
            assert observed_trace == branch_root.trace_id
            assert get_span_stack() == (branch_root.span_id,)

            async with client.start_as_current_span(
                f"branch_child_{branch_idx}",
                kind=SpanKind.TOOL,
            ) as branch_child:
                await asyncio.sleep(0.002 if branch_idx % 3 == 0 else 0.001)
                assert get_current_trace_id() == branch_root.trace_id
                assert branch_child.parent_span_id == branch_root.span_id
                assert get_span_stack() == (branch_root.span_id, branch_child.span_id)
                branch_child.set_output({"branch": branch_idx})

            assert get_current_span_id() == branch_root.span_id
            assert get_span_stack() == (branch_root.span_id,)
            return branch_root.trace_id, branch_root.span_id, branch_child.span_id

    results = await asyncio.gather(*(run_branch(i) for i in range(20)))

    assert get_current_trace_id() is None
    assert get_current_span_id() is None
    assert get_span_stack() == ()

    trace_ids = {trace_id for trace_id, _, _ in results}
    assert len(trace_ids) == 20
    assert len(sink.traces) == 20
    assert len(sink.spans) == 40

    spans_by_id: dict[str, dict[str, object]] = {str(s["span_id"]): s for s in sink.spans}
    for trace_id, root_id, child_id in results:
        root_dict = spans_by_id[root_id]
        child_dict = spans_by_id[child_id]
        assert root_dict["trace_id"] == trace_id
        assert root_dict["parent_span_id"] is None
        assert child_dict["trace_id"] == trace_id
        assert child_dict["parent_span_id"] == root_id

    for trace_dict in sink.traces:
        js_errors, py_errors = validate_document("trace.schema.json", trace_dict)
        assert js_errors == ()
        assert py_errors == ()


def test_thread_pool_context_isolation() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="thread-suite", sink=sink)

    def worker(idx: int) -> tuple[str, str]:
        with (
            client.start_as_current_span(f"thread_root_{idx}", kind=SpanKind.AGENT) as root,
            client.start_as_current_span(f"thread_child_{idx}", kind=SpanKind.TOOL) as child,
        ):
            assert child.parent_span_id == root.span_id
            assert get_span_stack() == (root.span_id, child.span_id)
            return root.trace_id, child.span_id

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(worker, range(12)))

    assert len({trace_id for trace_id, _ in outcomes}) == 12
    assert len(sink.traces) == 12
    assert get_current_trace_id() is None


async def test_exception_capture_and_reraise_sync_and_async() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(project="error-suite", sink=sink)

    @client.trace(kind=SpanKind.TOOL, name="failing_sync")
    def failing_sync() -> None:
        raise _SampleUserError("Call failed with Bearer super_secret_token_123456")

    @client.trace(kind=SpanKind.TOOL, name="failing_async")
    async def failing_async() -> None:
        await asyncio.sleep(0.001)
        raise _SampleUserError("Upstream failed for sk-live-secret9876543210")

    with pytest.raises(_SampleUserError, match="Bearer super_secret_token_123456"):
        failing_sync()

    assert get_current_trace_id() is None
    assert get_span_stack() == ()

    with pytest.raises(_SampleUserError, match="sk-live-secret9876543210"):
        await failing_async()

    assert get_current_trace_id() is None
    assert get_span_stack() == ()

    assert len(sink.spans) == 2
    assert len(sink.traces) == 2

    for span_dict in sink.spans:
        assert span_dict["status"] == ExecutionStatus.ERROR.value
        assert span_dict["ended_at"] is not None
        assert span_dict["duration_ms"] is not None
        error_obj = cast(dict[str, object], span_dict["error"])
        assert error_obj["type"] == "_SampleUserError"
        assert "super_secret_token_123456" not in str(error_obj["message"])
        assert "sk-live-secret9876543210" not in str(error_obj["message"])
        assert "super_secret_token_123456" not in str(error_obj["stacktrace"])

        js_errors, py_errors = validate_document("span.schema.json", span_dict)
        assert js_errors == ()
        assert py_errors == ()

    for trace_dict in sink.traces:
        assert trace_dict["status"] == ExecutionStatus.ERROR.value
        js_errors, py_errors = validate_document("trace.schema.json", trace_dict)
        assert js_errors == ()
        assert py_errors == ()


def test_failing_sink_never_crashes_host_function() -> None:
    client = AgentReplay(project="resilient-host", sink=_FailingSink())

    @client.trace
    def succeed(x: int) -> int:
        return x * 2

    assert succeed(21) == 42
    client.flush()
    client.shutdown()

    with (
        pytest.raises(_SampleUserError, match="host error preserved"),
        client.start_as_current_span("boom"),
    ):
        raise _SampleUserError("host error preserved")


def test_deterministic_sampling_and_error_override() -> None:
    with pytest.raises(ConfigurationError):
        AgentReplay(sampling_rate=1.5)

    drop_sink = InMemoryTraceSink()
    drop_client = AgentReplay(project="drop-all", sampling_rate=0.0, sink=drop_sink)
    with drop_client.start_as_current_span("ignored_ok"):
        pass
    with pytest.raises(_SampleUserError), drop_client.start_as_current_span("ignored_err"):
        raise _SampleUserError("dropped")
    assert len(drop_sink.spans) == 0
    assert len(drop_sink.traces) == 0

    # With always_sample_errors=True, clean traces drop while errored traces promote.
    err_override_sink = InMemoryTraceSink()
    err_override_client = AgentReplay(
        project="error-override",
        sampling_rate=0.0,
        always_sample_errors=True,
        sink=err_override_sink,
    )
    with err_override_client.start_as_current_span("clean_drop"):
        pass
    assert len(err_override_sink.traces) == 0

    with (
        pytest.raises(_SampleUserError),
        err_override_client.start_as_current_span("err_root") as root,
        err_override_client.start_as_current_span("err_child"),
    ):
        _ = root
        raise _SampleUserError("promote entire trace")

    assert len(err_override_sink.spans) == 2
    assert len(err_override_sink.traces) == 1
    assert err_override_sink.traces[0]["status"] == "error"

    # Deterministic sampling per trace_id at 0.5 rate.
    half_client = AgentReplay(project="half-sample", sampling_rate=0.5)
    sample_id = "01940f2a-3333-7000-8000-000000000003"
    first = half_client.tracer.should_sample(sample_id)
    for _ in range(10):
        assert half_client.tracer.should_sample(sample_id) == first


def test_security_redaction_and_client_lifecycle_hooks() -> None:
    sink = InMemoryTraceSink()
    test_api_key = "-".join(("sk", "live", "verysecretkeyvalue999"))
    client = AgentReplay(api_key=test_api_key, project="sec-project", sink=sink)

    assert test_api_key not in repr(client)
    assert client.api_key_fingerprint is not None
    assert len(client.api_key_fingerprint) == 64

    with client.start_as_current_span(
        "secret_input_span",
        input_data={"api_key": test_api_key, "max_tokens": 256, "note": "Bearer abcdefgh123456"},
    ) as span:
        span.set_attribute("authorization", "Bearer topsecret999")
        span.set_output({"ok": True})
        contract_dict = span.to_contract_dict()

    serialized = str(contract_dict)
    assert test_api_key not in serialized
    assert "topsecret999" not in serialized
    assert "abcdefgh123456" not in serialized
    assert cast(dict[str, object], contract_dict["input"])["max_tokens"] == 256
    assert cast(dict[str, object], contract_dict["input"])["api_key"] == "[REDACTED]"

    js_errors, py_errors = validate_document("span.schema.json", contract_dict)
    assert js_errors == ()
    assert py_errors == ()

    client.flush()
    client.shutdown()
    assert sink.flushed is True
    assert sink.is_shutdown is True

    # Default client no-op sink lifecycle + bare @trace decorator.
    configure(project="bare-trace", local_mode=True, sink=sink)

    @trace
    def bare_add(a: int, b: int) -> int:
        return a + b

    assert bare_add(2, 3) == 5
    noop_client = AgentReplay(sink=None)
    noop_client.flush()
    noop_client.shutdown()
