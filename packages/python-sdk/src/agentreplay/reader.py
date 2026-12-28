"""Local JSONL trace reader, contract validator, and terminal tree formatter."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from agentreplay.exceptions import AgentReplayError
from agentreplay_contracts.models import Span as ContractSpan
from agentreplay_contracts.models import Trace as ContractTrace
from agentreplay_contracts.validator import SCHEMAS_DIR, validate_document


class TraceValidationError(AgentReplayError):
    """Raised when a recorded JSONL trace fails JSON parsing or contract validation."""


def _validate_trace_payload(payload: object, *, line_number: int, path: Path) -> ContractTrace:
    if SCHEMAS_DIR.is_dir():
        js_errors, py_errors = validate_document("trace.schema.json", payload)
        if js_errors or py_errors:
            details = "; ".join([*js_errors, *py_errors])
            msg = f"Invalid trace in {path}:{line_number}: {details}"
            raise TraceValidationError(msg)
    try:
        return ContractTrace.model_validate(payload)
    except Exception as exc:
        msg = f"Invalid trace in {path}:{line_number}: {exc}"
        raise TraceValidationError(msg) from exc


def load_traces_jsonl(path: str | Path) -> list[ContractTrace]:
    """Read and validate every trace line from a recorded `.jsonl` file."""
    target = Path(path)
    if not target.is_file():
        msg = f"Trace JSONL file not found: {target}"
        raise FileNotFoundError(msg)

    traces: list[ContractTrace] = []
    raw_lines = target.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            parsed: object = json.loads(stripped)
        except json.JSONDecodeError as exc:
            msg = f"Malformed JSON at {target}:{line_no}: {exc}"
            raise TraceValidationError(msg) from exc
        traces.append(_validate_trace_payload(parsed, line_number=line_no, path=target))

    if not traces:
        msg = f"Trace JSONL file contains no trace records: {target}"
        raise TraceValidationError(msg)
    return traces


def load_trace_jsonl(path: str | Path, *, line_index: int = -1) -> ContractTrace:
    """Read and contract-validate a recorded `.jsonl` trace file, returning one Trace."""
    traces = load_traces_jsonl(path)
    try:
        return traces[line_index]
    except IndexError as exc:
        msg = f"Trace line_index={line_index} out of range for {path} ({len(traces)} traces)"
        raise TraceValidationError(msg) from exc


def _parse_iso_ms(ts: str | None) -> float | None:
    if not ts:
        return None
    normalized = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    try:
        return datetime.fromisoformat(normalized).timestamp() * 1000.0
    except ValueError:
        return None


def _compute_trace_duration_ms(
    trace: ContractTrace, root_span: ContractSpan | None
) -> float | None:
    start_ms = _parse_iso_ms(trace.started_at)
    end_ms = _parse_iso_ms(trace.ended_at)
    if start_ms is not None and end_ms is not None:
        return round(max(0.0, end_ms - start_ms), 2)
    if root_span is not None and root_span.duration_ms is not None:
        return round(root_span.duration_ms, 2)
    return None


def _format_span_line(span: ContractSpan) -> str:
    duration_part = f"{span.duration_ms:.2f}ms" if span.duration_ms is not None else "n/a"
    details: list[str] = [span.status.value, duration_part]

    if span.provider and span.model:
        details.append(f"{span.provider}/{span.model}")
    elif span.model:
        details.append(span.model)

    if span.usage is not None:
        token_text = (
            f"tokens={span.usage.input_tokens}in/{span.usage.output_tokens}out"
            f"/{span.usage.total_tokens}total"
        )
        if span.usage.estimated_cost_usd is not None:
            token_text += f" (${span.usage.estimated_cost_usd:.6f})"
        details.append(token_text)

    return f"[{span.kind.value}] {span.name} ({', '.join(details)})"


def format_trace_tree(trace: ContractTrace | Mapping[str, object]) -> str:
    """Reconstruct parent-child span hierarchy and format a readable terminal tree."""
    model = trace if isinstance(trace, ContractTrace) else ContractTrace.model_validate(dict(trace))

    spans_by_id: dict[str, ContractSpan] = {span.span_id: span for span in model.spans}
    children_by_parent: dict[str | None, list[ContractSpan]] = defaultdict(list)

    for span in model.spans:
        parent_key = span.parent_span_id if span.parent_span_id in spans_by_id else None
        children_by_parent[parent_key].append(span)

    for child_list in children_by_parent.values():
        child_list.sort(key=lambda s: (s.started_at, s.span_id))

    root_candidates = children_by_parent.get(None, [])
    root_span = spans_by_id.get(model.root_span_id) or (
        root_candidates[0] if root_candidates else None
    )

    trace_dur = _compute_trace_duration_ms(model, root_span)
    dur_label = f"{trace_dur:.2f}ms" if trace_dur is not None else "n/a"

    redaction = model.redaction_summary
    rules_label = ", ".join(redaction.rules_applied) if redaction.rules_applied else "none"
    strategy_label = redaction.strategy or "default"

    lines: list[str] = [
        f"Trace {model.trace_id} | status={model.status.value.upper()} | duration={dur_label} | spans={len(model.spans)}",
        (
            f"Redaction: enabled={redaction.redacted} ({strategy_label}) | "
            f"fields_redacted={redaction.fields_redacted} | rules=[{rules_label}]"
        ),
    ]

    visited: set[str] = set()

    def _render_node(span: ContractSpan, prefix: str, is_last: bool) -> None:
        if span.span_id in visited:
            return
        visited.add(span.span_id)

        connector = "└── " if is_last else "├── "
        lines.append(f"{prefix}{connector}{_format_span_line(span)}")

        child_prefix = prefix + ("    " if is_last else "│   ")
        children = children_by_parent.get(span.span_id, [])

        if span.error is not None:
            err_connector = "└── " if not children else "├── "
            lines.append(
                f"{child_prefix}{err_connector}! ERROR {span.error.type}: {span.error.message}"
            )

        for idx, child in enumerate(children):
            _render_node(child, child_prefix, idx == len(children) - 1)

    top_nodes = list(root_candidates)
    # Ensure explicit root_span renders first if present among top-level nodes.
    if root_span is not None and root_span in top_nodes:
        top_nodes.remove(root_span)
        top_nodes.insert(0, root_span)

    for idx, top_span in enumerate(top_nodes):
        _render_node(top_span, "", idx == len(top_nodes) - 1)

    # Render any disconnected spans in case of unusual trace topology.
    remaining = [s for s in model.spans if s.span_id not in visited]
    for idx, orphan in enumerate(remaining):
        _render_node(orphan, "", idx == len(remaining) - 1)

    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    out: Callable[[str], None] = print,
    err_out: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr),
) -> int:
    """CLI entrypoint: `uv run python -m agentreplay.reader <path-to-jsonl>`."""
    parser = argparse.ArgumentParser(
        prog="python -m agentreplay.reader",
        description="Validate and display an AgentReplay JSONL trace tree.",
    )
    parser.add_argument("path", help="Path to a recorded .jsonl trace file")
    parser.add_argument(
        "--all",
        action="store_true",
        dest="show_all",
        help="Render every trace line in the JSONL file instead of only the latest trace.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        traces = load_traces_jsonl(args.path)
    except (FileNotFoundError, TraceValidationError) as exc:
        err_out(f"Error: {exc}")
        return 1

    selected = traces if args.show_all else [traces[-1]]
    for idx, trace in enumerate(selected):
        if idx > 0:
            out("")
        out(format_trace_tree(trace))
    return 0


if __name__ == "__main__":
    sys.exit(main())
