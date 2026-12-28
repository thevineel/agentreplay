"""Self-contained AgentReplay example: instrumented async tool-calling failure & local replay trace."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agentreplay import AgentReplay, SpanKind, format_trace_tree, load_trace_jsonl


async def simulate_llm_plan(client: AgentReplay, customer_query: str) -> dict[str, object]:
    """Simulate an LLM invocation deciding to invoke `search_customer`."""
    async with client.start_as_current_span(
        "generate_response",
        kind=SpanKind.LLM,
        provider="openai",
        model="gpt-4o-mini",
        input_data={
            "messages": [
                {"role": "system", "content": "Look up customer order status before replying."},
                {"role": "user", "content": customer_query},
            ]
        },
    ) as llm_span:
        await asyncio.sleep(0.01)
        llm_span.set_usage(input_tokens=350, output_tokens=120, cost_usd=0.000125)
        decision: dict[str, object] = {
            "tool": "search_customer",
            "arguments": {"order_id": "123"},
        }
        llm_span.add_event("llm.tool_call_requested", decision)
        llm_span.set_output(decision)
        return decision


async def run_search_customer_tool(client: AgentReplay, order_id: str) -> dict[str, object]:
    """Simulate an upstream CRM tool call that times out."""
    async with client.start_as_current_span(
        "search_customer",
        kind=SpanKind.TOOL,
        provider="internal-crm",
        attributes={"tool.name": "search_customer", "order.id": order_id},
        input_data={"order_id": order_id},
    ) as tool_span:
        await asyncio.sleep(0.01)
        tool_span.add_event("tool.timeout", {"order_id": order_id, "timeout_ms": 5000})
        raise TimeoutError("Tool execution timed out")


async def main() -> None:
    sample_email = "alex.rivera@example.com"
    sample_auth = "Bearer demo-credential-9988776655"
    customer_query = (
        f"Where is my refund for order 123? Contact {sample_email}. Auth: {sample_auth}"
    )

    trace_id: str | None = None

    try:
        async with (
            AgentReplay(project="support-agent", local_mode=True) as client,
            client.start_as_current_span(
                "customer_support_agent",
                kind=SpanKind.AGENT,
                input_data={
                    "order_id": "123",
                    "customer_email": sample_email,
                    "authorization": sample_auth,
                    "query": customer_query,
                },
            ) as agent_span,
        ):
            trace_id = agent_span.trace_id
            plan = await simulate_llm_plan(client, customer_query)
            args = plan["arguments"]
            order_id = str(args["order_id"]) if isinstance(args, dict) else "123"
            await run_search_customer_tool(client, order_id)
    except TimeoutError as exc:
        print(f"Captured expected agent failure after span & recorder close: {exc}")

    if trace_id is None:
        raise RuntimeError("Trace ID was not recorded")

    trace_file = Path(".agentreplay/traces") / f"{trace_id}.jsonl"
    raw_jsonl = trace_file.read_text(encoding="utf-8")
    if sample_email in raw_jsonl:
        raise RuntimeError("Raw email leaked into JSONL trace!")
    if "demo-credential-9988776655" in raw_jsonl:
        raise RuntimeError("Raw bearer token leaked into JSONL trace!")

    validated_trace = load_trace_jsonl(trace_file)
    print(f"Validated trace file: {trace_file}")
    print(format_trace_tree(validated_trace))


if __name__ == "__main__":
    asyncio.run(main())
