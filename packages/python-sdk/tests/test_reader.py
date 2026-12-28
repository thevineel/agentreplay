"""Unit tests for AgentReplay local JSONL trace reader and tree formatter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentreplay import (
    AgentReplay,
    SpanKind,
    TraceValidationError,
    format_trace_tree,
    load_trace_jsonl,
    load_traces_jsonl,
)
from agentreplay.reader import main as reader_main


def test_load_trace_jsonl_and_format_trace_tree(tmp_path: Path) -> None:
    out_dir = tmp_path / "traces"

    with (
        AgentReplay(project="support-agent", local_mode=True, output_dir=out_dir) as client,
        pytest.raises(TimeoutError),
        client.start_as_current_span(
            "customer_support_agent",
            kind=SpanKind.AGENT,
            input_data={"email": "alice@example.com", "authorization": "Bearer secret-tok-123"},
        ) as root,
    ):
        trace_id = root.trace_id
        with client.start_as_current_span(
            "generate_response",
            kind=SpanKind.LLM,
            provider="openai",
            model="gpt-4o-mini",
        ) as llm:
            llm.set_usage(350, 120, cost_usd=0.000125)
            llm.set_output({"tool": "search_customer"})

        with client.start_as_current_span(
            "search_customer",
            kind=SpanKind.TOOL,
        ):
            raise TimeoutError("Tool execution timed out")

    jsonl_path = out_dir / f"{trace_id}.jsonl"
    assert jsonl_path.is_file()

    trace = load_trace_jsonl(jsonl_path)
    assert trace.trace_id == trace_id
    assert trace.status.value == "error"
    assert len(trace.spans) == 3

    tree = format_trace_tree(trace)
    assert trace_id in tree
    assert "status=ERROR" in tree
    assert "[agent] customer_support_agent" in tree
    assert "[llm] generate_response" in tree
    assert "openai/gpt-4o-mini" in tree
    assert "tokens=350in/120out/470total ($0.000125)" in tree
    assert "[tool] search_customer" in tree
    assert "! ERROR TimeoutError: Tool execution timed out" in tree
    assert "fields_redacted=" in tree

    # Also accepts raw dict mapping directly.
    tree_from_dict = format_trace_tree(trace.model_dump(mode="json"))
    assert tree_from_dict == tree


def test_load_trace_jsonl_multi_line_and_error_cases(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(FileNotFoundError):
        load_trace_jsonl(missing)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n   \n", encoding="utf-8")
    with pytest.raises(TraceValidationError, match="no trace records"):
        load_trace_jsonl(empty)

    malformed = tmp_path / "malformed.jsonl"
    malformed.write_text("{bad json\n", encoding="utf-8")
    with pytest.raises(TraceValidationError, match="Malformed JSON"):
        load_trace_jsonl(malformed)

    bad_contract = tmp_path / "bad_contract.jsonl"
    bad_contract.write_text(json.dumps({"schema_version": "2.0"}) + "\n", encoding="utf-8")
    with pytest.raises(TraceValidationError, match="Invalid trace"):
        load_trace_jsonl(bad_contract)

    # Multi-line file with blank separator line.
    out_dir = tmp_path / "multi"
    with (
        AgentReplay(project="multi", local_mode=True, output_dir=out_dir) as client,
        client.start_as_current_span("op_1") as sp1,
    ):
        t1 = sp1.trace_id
    single_file = out_dir / f"{t1}.jsonl"
    line = single_file.read_text(encoding="utf-8").strip()
    multi_file = tmp_path / "combined.jsonl"
    multi_file.write_text(f"{line}\n\n{line}\n", encoding="utf-8")

    all_traces = load_traces_jsonl(multi_file)
    assert len(all_traces) == 2
    with pytest.raises(TraceValidationError, match="out of range"):
        load_trace_jsonl(multi_file, line_index=5)


def test_reader_cli_main_and_orphan_span_rendering(tmp_path: Path) -> None:
    out_dir = tmp_path / "cli"
    with (
        AgentReplay(project="cli-proj", local_mode=True, output_dir=out_dir) as client,
        client.start_as_current_span("cli_root") as root,
    ):
        trace_id = root.trace_id
        root.set_attribute("llm.model_name", "custom-model")

    jsonl_path = out_dir / f"{trace_id}.jsonl"
    # Duplicate line to test --all rendering.
    content = jsonl_path.read_text(encoding="utf-8")
    jsonl_path.write_text(content + content, encoding="utf-8")

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    rc = reader_main(
        [str(jsonl_path), "--all"], out=stdout_lines.append, err_out=stderr_lines.append
    )
    assert rc == 0
    assert stderr_lines == []
    assert any("[chain] cli_root" in line for line in stdout_lines)

    # Missing file returns non-zero exit code 1 with clean error message.
    stderr_err: list[str] = []
    rc_err = reader_main(
        [str(tmp_path / "nope.jsonl")], out=stdout_lines.append, err_out=stderr_err.append
    )
    assert rc_err == 1
    assert any("Error:" in msg for msg in stderr_err)
