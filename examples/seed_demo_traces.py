"""Seed 30 realistic agent traces into the local AgentReplay API for dashboard exploration."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from agentreplay import AgentReplay, SpanKind

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)


@dataclass(frozen=True)
class TraceScenario:
    """Deterministic scenario specification for a seeded trace."""

    agent_name: str
    llm_name: str
    tool_name: str
    provider: str
    model: str
    session_id: str
    prompt: str
    sleep_llm_s: float
    sleep_tool_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    failure_kind: str | None = None
    failure_message: str | None = None


_SESSIONS: tuple[str, ...] = (
    "01941000-1111-7000-8000-000000000101",
    "01941000-1111-7000-8000-000000000102",
    "01941000-1111-7000-8000-000000000103",
    "01941000-1111-7000-8000-000000000104",
    "01941000-1111-7000-8000-000000000105",
)

_MODEL_SPECS: tuple[tuple[str, str, float], ...] = (
    ("openai", "gpt-4o-mini", 0.00014),
    ("google", "gemini-2.5-flash", 0.00009),
    ("anthropic", "claude-sonnet-4-5", 0.00048),
)

_AGENT_TEMPLATES: tuple[tuple[str, str, str, str], ...] = (
    (
        "customer_support_agent",
        "generate_support_reply",
        "search_customer",
        "Where is my refund for order ORD-{idx}?",
    ),
    (
        "billing_reconciliation_agent",
        "plan_invoice_check",
        "fetch_ledger_entries",
        "Verify settlement balance for invoice INV-{idx}",
    ),
    (
        "docs_rag_assistant",
        "synthesize_answer",
        "vector_kb_lookup",
        "How do I rotate tenant API keys in project-{idx}?",
    ),
    (
        "checkout_guard_agent",
        "evaluate_fraud_signal",
        "score_payment_risk",
        "Inspect authorization spike for cart CART-{idx}",
    ),
)


def build_scenarios(count: int) -> list[TraceScenario]:
    """Generate `count` varied scenarios spanning ok/error runs, models, and sessions."""
    scenarios: list[TraceScenario] = []
    for idx in range(count):
        agent_name, llm_name, tool_name, prompt_tpl = _AGENT_TEMPLATES[idx % len(_AGENT_TEMPLATES)]
        provider, model, cost_usd = _MODEL_SPECS[idx % len(_MODEL_SPECS)]
        session_id = _SESSIONS[idx % len(_SESSIONS)]

        failure_kind: str | None = None
        failure_message: str | None = None
        if idx % 5 == 4:
            failure_kind = "TimeoutError" if idx % 2 == 0 else "ValueError"
            failure_message = (
                f"Upstream {tool_name} exceeded 5000ms deadline for request #{idx + 1}"
                if failure_kind == "TimeoutError"
                else f"Invalid payload schema returned by {tool_name} for item #{idx + 1}"
            )

        scenarios.append(
            TraceScenario(
                agent_name=agent_name,
                llm_name=llm_name,
                tool_name=tool_name,
                provider=provider,
                model=model,
                session_id=session_id,
                prompt=prompt_tpl.format(idx=100 + idx),
                sleep_llm_s=0.008 + (idx % 4) * 0.004,
                sleep_tool_s=0.015 + (idx % 5) * 0.008,
                input_tokens=240 + (idx * 23) % 450,
                output_tokens=85 + (idx * 17) % 210,
                cost_usd=round(cost_usd * (1.0 + (idx % 3) * 0.25), 6),
                failure_kind=failure_kind,
                failure_message=failure_message,
            )
        )
    return scenarios


async def run_scenario(client: AgentReplay, scenario: TraceScenario, idx: int) -> bool:
    """Execute one instrumented multi-span agent trace and return True on ok, False on error."""
    sample_email = f"user.{idx}@example.com"
    try:
        async with client.start_as_current_span(
            scenario.agent_name,
            kind=SpanKind.AGENT,
            session_id=scenario.session_id,
            input_data={
                "request_id": str(uuid.uuid4()),
                "customer_email": sample_email,
                "prompt": scenario.prompt,
            },
        ) as root_span:
            async with client.start_as_current_span(
                scenario.llm_name,
                kind=SpanKind.LLM,
                provider=scenario.provider,
                model=scenario.model,
                input_data={"messages": [{"role": "user", "content": scenario.prompt}]},
            ) as llm_span:
                await asyncio.sleep(scenario.sleep_llm_s)
                llm_span.set_usage(
                    input_tokens=scenario.input_tokens,
                    output_tokens=scenario.output_tokens,
                    cost_usd=scenario.cost_usd,
                )
                llm_span.add_event(
                    "llm.tool_call_planned",
                    {"tool": scenario.tool_name, "model": scenario.model},
                )
                llm_span.set_output({"tool_call": scenario.tool_name, "status": "planned"})

            tool_kind = SpanKind.RETRIEVER if "lookup" in scenario.tool_name else SpanKind.TOOL
            async with client.start_as_current_span(
                scenario.tool_name,
                kind=tool_kind,
                provider="internal-services",
                attributes={"tool.name": scenario.tool_name, "demo.index": idx},
                input_data={"query": scenario.prompt},
            ) as tool_span:
                await asyncio.sleep(scenario.sleep_tool_s)
                if scenario.failure_kind == "TimeoutError":
                    tool_span.add_event("tool.timeout", {"deadline_ms": 5000})
                    raise TimeoutError(scenario.failure_message or "Tool execution timed out")
                if scenario.failure_kind == "ValueError":
                    tool_span.add_event("tool.validation_error", {"field": "payload"})
                    raise ValueError(scenario.failure_message or "Invalid tool response payload")
                tool_output = {"ok": True, "records": 3, "index": idx}
                tool_span.set_output(tool_output)

            root_span.set_output({"status": "completed", "tool": scenario.tool_name})
        return True
    except (TimeoutError, ValueError):
        return False


async def resolve_project_id(api_key: str, explicit_project_id: str | None) -> str:
    """Resolve the project UUID matching `api_key` (via --project-id or local DB lookup)."""
    if explicit_project_id and explicit_project_id.strip():
        return explicit_project_id.strip()

    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

    from sqlalchemy import select

    from backend.database.models import ApiKey
    from backend.database.session import create_async_db_engine, create_session_maker
    from backend.security.api_keys import hash_api_key

    engine = create_async_db_engine()
    session_maker = create_session_maker(engine)
    try:
        async with session_maker() as session:
            proj_id = await session.scalar(
                select(ApiKey.project_id).where(ApiKey.key_hash == hash_api_key(api_key))
            )
            if proj_id is None:
                raise RuntimeError(
                    "API key not found in local database and --project-id was not provided."
                )
            return str(proj_id)
    finally:
        await engine.dispose()


async def seed_traces(
    endpoint: str,
    api_key: str,
    count: int,
    project_id: str | None = None,
) -> tuple[int, int, int]:
    """Send `count` varied traces to the AgentReplay backend and verify batch export."""
    resolved_project_id = await resolve_project_id(api_key, project_id)
    scenarios = build_scenarios(count)
    ok_count = 0
    error_count = 0

    async with AgentReplay(
        project=resolved_project_id,
        local_mode=False,
        endpoint=endpoint,
        api_key=api_key,
        batch_size=15,
        flush_interval_s=0.5,
    ) as client:
        for idx, scenario in enumerate(scenarios):
            succeeded = await run_scenario(client, scenario, idx)
            if succeeded:
                ok_count += 1
            else:
                error_count += 1
        recorder = client.recorder
        if recorder is not None:
            recorder.flush(timeout_s=10.0)
            stats = recorder.stats
            if stats.failed > 0 or stats.dropped > 0 or stats.exported < count:
                raise RuntimeError(
                    f"Batch export incomplete (exported={stats.exported}, "
                    f"failed={stats.failed}, dropped={stats.dropped}, expected={count})."
                )
            return ok_count, error_count, stats.exported

    return ok_count, error_count, ok_count + error_count


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed 30 varied demo traces into the AgentReplay backend API.",
    )
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("AGENTREPLAY_API_URL", "http://localhost:8000"),
        help="AgentReplay FastAPI base URL (default: $AGENTREPLAY_API_URL or http://localhost:8000)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("AGENTREPLAY_API_KEY", ""),
        help="Scoped project API key (default: $AGENTREPLAY_API_KEY)",
    )
    parser.add_argument(
        "--project-id",
        default=os.environ.get("AGENTREPLAY_PROJECT_ID", ""),
        help="Target project UUID (default: $AGENTREPLAY_PROJECT_ID or auto-resolved from local DB)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=30,
        help="Number of demo traces to generate and ingest (default: 30)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = _parse_args(argv)
    api_key = str(args.api_key).strip()
    if not api_key:
        print(
            "Error: AGENTREPLAY_API_KEY is required (pass --api-key or set AGENTREPLAY_API_KEY).",
            file=sys.stderr,
        )
        return 1

    ok_count, error_count, exported = asyncio.run(
        seed_traces(
            endpoint=str(args.endpoint),
            api_key=api_key,
            count=int(args.count),
            project_id=str(args.project_id) or None,
        ),
    )
    print(
        f"Seeded {exported} traces to {args.endpoint} (ok={ok_count}, error={error_count}).",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
