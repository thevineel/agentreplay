import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TraceDetailWorkbench } from "@/components/traces/detail/TraceDetailWorkbench";
import {
  MIN_BAR_WIDTH_PCT,
  TRACE_ROW_HEIGHT,
  buildTraceTree,
  computeVirtualWindow,
  projectVisibleRows,
} from "@/lib/trace-tree";
import type {
  ArtifactMetadataItem,
  ArtifactRef,
  EventRecordItem,
  SpanRecordItem,
  TraceSummaryItem,
} from "@/lib/types";

vi.mock("next/navigation", () => ({
  usePathname: () => "/traces/01940f2a-1111-7000-8000-000000000001",
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
  }),
}));

const TRACE_ID = "01940f2a-1111-7000-8000-000000000001";
const ROOT_SPAN_ID = "01940f2a-2222-7000-8000-000000000001";
const LLM_SPAN_ID = "01940f2a-2222-7000-8000-000000000002";
const TOOL_SPAN_ID = "01940f2a-2222-7000-8000-000000000003";
const ARTIFACT_ID = "01940f2a-4444-7000-8000-000000000009";

function makeSpan(overrides: Partial<SpanRecordItem> = {}): SpanRecordItem {
  return {
    span_id: ROOT_SPAN_ID,
    trace_id: TRACE_ID,
    parent_span_id: null,
    kind: "agent",
    name: "customer_support_agent",
    status: "ok",
    provider: null,
    model: null,
    started_at: "2026-12-28T12:00:00.000Z",
    ended_at: "2026-12-28T12:00:01.000Z",
    duration_ms: 1000,
    attributes: { "openinference.span.kind": "AGENT" },
    input: { query: "Where is my refund?" },
    output: { status: "delegated" },
    usage: null,
    error: null,
    replay_provenance: { dependency_source: "recorded", source_span_id: null },
    ...overrides,
  };
}

function makeSampleBundle() {
  const artifactRef: ArtifactRef = {
    artifact_id: ARTIFACT_ID,
    object_key: `org/proj/${TRACE_ID}/${LLM_SPAN_ID}/${ARTIFACT_ID}.json`,
    content_type: "application/json",
    sha256_checksum: "a".repeat(64),
    size_bytes: 24_576,
    redacted: true,
  };

  const trace: TraceSummaryItem = {
    trace_id: TRACE_ID,
    project_id: "01940f2a-0000-7000-8000-000000000001",
    session_id: "01940f2a-9999-7000-8000-000000000001",
    status: "error",
    started_at: "2026-12-28T12:00:00.000Z",
    ended_at: "2026-12-28T12:00:01.000Z",
    duration_ms: 1000,
    root_span_id: ROOT_SPAN_ID,
    root_name: "customer_support_agent",
    models: ["gpt-4o-mini"],
    error_preview: { type: "TimeoutError", message: "CRM lookup exceeded 5000ms" },
    span_count: 3,
    error_count: 1,
    total_tokens: 470,
    estimated_cost_usd: 0.00014,
    resource_attributes: { "service.name": "support-agent" },
    redaction_summary: {
      redacted: true,
      fields_redacted: 2,
      rules_applied: ["email", "bearer_token"],
      strategy: "redactor_v1",
    },
    created_at: "2026-12-28T12:00:00.000Z",
  };

  const spans: SpanRecordItem[] = [
    makeSpan(),
    makeSpan({
      span_id: LLM_SPAN_ID,
      parent_span_id: ROOT_SPAN_ID,
      kind: "llm",
      name: "generate_support_reply",
      status: "ok",
      provider: "openai",
      model: "gpt-4o-mini",
      started_at: "2026-12-28T12:00:00.100Z",
      ended_at: "2026-12-28T12:00:00.400Z",
      duration_ms: 300,
      attributes: { "llm.model_name": "gpt-4o-mini" },
      input: { prompt: "Inspect order #123" },
      output: artifactRef,
      usage: {
        input_tokens: 350,
        output_tokens: 120,
        total_tokens: 470,
        estimated_cost_usd: 0.00014,
      },
    }),
    makeSpan({
      span_id: TOOL_SPAN_ID,
      parent_span_id: ROOT_SPAN_ID,
      kind: "tool",
      name: "search_customer",
      status: "error",
      provider: "internal-crm",
      model: null,
      started_at: "2026-12-28T12:00:00.450Z",
      ended_at: "2026-12-28T12:00:00.950Z",
      duration_ms: 500,
      attributes: { "tool.name": "search_customer" },
      input: { order_id: "123" },
      output: null,
      error: {
        type: "TimeoutError",
        message: "CRM lookup exceeded 5000ms",
        stacktrace: "Traceback (most recent call last):\n  TimeoutError: CRM lookup exceeded 5000ms",
        retryable: true,
      },
    }),
  ];

  const events: EventRecordItem[] = [
    {
      event_id: "01940f2a-5555-7000-8000-000000000001",
      span_id: TOOL_SPAN_ID,
      event_type: "tool.timeout",
      timestamp: "2026-12-28T12:00:00.950Z",
      payload: { deadline_ms: 5000 },
      attributes: {},
    },
  ];

  const artifacts: ArtifactMetadataItem[] = [
    {
      artifact_id: ARTIFACT_ID,
      span_id: LLM_SPAN_ID,
      object_key: artifactRef.object_key,
      content_type: "application/json",
      sha256_checksum: artifactRef.sha256_checksum,
      size_bytes: artifactRef.size_bytes,
      redacted: true,
      created_at: "2026-12-28T12:00:00.400Z",
    },
  ];

  return { trace, spans, events, artifacts, artifactRef };
}

describe("trace-tree pure utilities", () => {
  it("builds nested tree, handles orphan spans, propagates hasDescendantError, and computes minimum bar width", () => {
    const parent = makeSpan({
      span_id: ROOT_SPAN_ID,
      status: "error",
      error: { type: "ValueError", message: "bad leaf", retryable: false },
      started_at: "2026-12-28T12:00:00.000Z",
      ended_at: "2026-12-28T12:00:01.000Z",
      duration_ms: 1000,
    });
    const subMsChild = makeSpan({
      span_id: LLM_SPAN_ID,
      parent_span_id: ROOT_SPAN_ID,
      kind: "llm",
      name: "fast_check",
      started_at: "2026-12-28T12:00:00.100Z",
      ended_at: "2026-12-28T12:00:00.100Z",
      duration_ms: 0.2,
    });
    const nestedErrorGrandchild = makeSpan({
      span_id: TOOL_SPAN_ID,
      parent_span_id: LLM_SPAN_ID,
      kind: "tool",
      name: "failing_leaf",
      status: "error",
      started_at: "2026-12-28T12:00:00.200Z",
      ended_at: "2026-12-28T12:00:00.500Z",
      duration_ms: 300,
      error: { type: "ValueError", message: "bad leaf", retryable: false },
    });
    const orphanSpan = makeSpan({
      span_id: "01940f2a-2222-7000-8000-000000000099",
      parent_span_id: "01940f2a-9999-7000-8000-ffffffffffff",
      kind: "chain",
      name: "orphan_worker",
      started_at: "2026-12-28T12:00:00.600Z",
      ended_at: "2026-12-28T12:00:00.800Z",
      duration_ms: 200,
    });

    const tree = buildTraceTree([nestedErrorGrandchild, orphanSpan, subMsChild, parent]);

    expect(tree.totalSpanCount).toBe(4);
    expect(tree.roots).toHaveLength(2);
    expect(tree.roots[0]?.span.span_id).toBe(ROOT_SPAN_ID);
    expect(tree.roots[0]?.hasDescendantError).toBe(true);
    expect(tree.nodesById[LLM_SPAN_ID]?.hasDescendantError).toBe(true);
    expect(tree.roots[1]?.isOrphan).toBe(true);
    expect(tree.defaultSelectedSpanId).toBe(TOOL_SPAN_ID);

    const expanded = projectVisibleRows(tree, new Set());
    expect(expanded.map((r) => r.spanId)).toEqual([
      ROOT_SPAN_ID,
      LLM_SPAN_ID,
      TOOL_SPAN_ID,
      orphanSpan.span_id,
    ]);
    // Sub-ms span receives minimum visible width.
    expect(expanded[1]?.widthPct).toBeGreaterThanOrEqual(MIN_BAR_WIDTH_PCT);

    // Collapsing LLM hides its failing grandchild cleanly.
    const collapsed = projectVisibleRows(tree, new Set([LLM_SPAN_ID]));
    expect(collapsed.map((r) => r.spanId)).toEqual([
      ROOT_SPAN_ID,
      LLM_SPAN_ID,
      orphanSpan.span_id,
    ]);
    expect(collapsed[1]?.isCollapsed).toBe(true);
    expect(collapsed[1]?.hasDescendantError).toBe(true);
  });

  it("handles a 1,000-span nested trace quickly and slices virtual window cleanly", () => {
    const spans: SpanRecordItem[] = [];
    const baseMs = Date.parse("2026-12-28T12:00:00.000Z");

    for (let i = 0; i < 1000; i += 1) {
      const hex = i.toString(16).padStart(12, "0");
      const spanId = `01940f2a-7777-7000-8000-${hex}`;
      const parentIdx = i === 0 ? null : Math.floor((i - 1) / 4);
      const parentHex =
        parentIdx !== null ? parentIdx.toString(16).padStart(12, "0") : null;
      spans.push(
        makeSpan({
          span_id: spanId,
          parent_span_id: parentHex ? `01940f2a-7777-7000-8000-${parentHex}` : null,
          kind: i % 3 === 0 ? "llm" : "tool",
          name: `span_${i}`,
          started_at: new Date(baseMs + i).toISOString(),
          ended_at: new Date(baseMs + i + 25).toISOString(),
          duration_ms: 25,
        }),
      );
    }

    const t0 = performance.now();
    const tree = buildTraceTree(spans);
    const rows = projectVisibleRows(tree, new Set());
    const win = computeVirtualWindow(rows.length, 3600, 540, TRACE_ROW_HEIGHT, 10);
    const elapsedMs = performance.now() - t0;

    expect(rows).toHaveLength(1000);
    expect(win.totalHeight).toBe(1000 * TRACE_ROW_HEIGHT);
    expect(win.endIndex - win.startIndex).toBeLessThan(60);
    expect(elapsedMs).toBeLessThan(250);
  });
});

describe("TraceDetailWorkbench", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("auto-selects first error span, syncs 3 panels, collapses/expands, and lazy-loads ArtifactRef previews", async () => {
    const { trace, spans, events, artifacts } = makeSampleBundle();
    const artifactPayload = { messages: [{ role: "assistant", content: "Large prompt preview" }] };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}`)) {
        return new Response(JSON.stringify(trace), { status: 200 });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/spans`)) {
        return new Response(JSON.stringify({ trace_id: TRACE_ID, items: spans }), {
          status: 200,
        });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/events`)) {
        return new Response(JSON.stringify({ trace_id: TRACE_ID, items: events }), {
          status: 200,
        });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/artifacts`)) {
        return new Response(
          JSON.stringify({ trace_id: TRACE_ID, items: artifacts }),
          { status: 200 },
        );
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/artifacts/${ARTIFACT_ID}`)) {
        return new Response(JSON.stringify(artifactPayload), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<TraceDetailWorkbench traceId={TRACE_ID} />);

    // Auto-selects failing tool span and opens Error tab.
    expect(await screen.findByTestId("inspector-span-name")).toHaveTextContent(
      "search_customer",
    );
    expect(screen.getByTestId("redaction-pill")).toHaveTextContent("Redacted (2)");
    expect(screen.getByText("CRM lookup exceeded 5000ms")).toBeInTheDocument();
    expect(screen.getByText(/Traceback \(most recent call last\)/)).toBeInTheDocument();

    // Header actions point to Replay Studio.
    expect(screen.getByRole("link", { name: /Open in Replay Studio/i })).toHaveAttribute(
      "href",
      `/replay?traceId=${TRACE_ID}`,
    );

    // Events tab shows tool.timeout event.
    fireEvent.click(screen.getByRole("tab", { name: /Events/i }));
    expect(screen.getByText("tool.timeout")).toBeInTheDocument();

    // Clicking timeline bar for LLM span updates Inspector & Replay-from-span link.
    fireEvent.click(screen.getByTestId(`timeline-row-${LLM_SPAN_ID}`));
    expect(screen.getByTestId("inspector-span-name")).toHaveTextContent(
      "generate_support_reply",
    );
    expect(
      screen.getByRole("link", { name: /Replay from This Span/i }),
    ).toHaveAttribute(
      "href",
      `/replay?traceId=${TRACE_ID}&focusSpanId=${LLM_SPAN_ID}`,
    );

    // Metadata tab displays token usage.
    fireEvent.click(screen.getByRole("tab", { name: /Metadata/i }));
    const inspector = screen.getByTestId("span-inspector-panel");
    expect(within(inspector).getByText("350")).toBeInTheDocument();
    expect(within(inspector).getByText("120")).toBeInTheDocument();
    expect(within(inspector).getByText("470")).toBeInTheDocument();

    // I/O tab shows offloaded ArtifactRef card and lazy-loads content on Load Preview.
    fireEvent.click(screen.getByRole("tab", { name: /I\/O/i }));
    const artCard = screen.getByTestId(`artifact-ref-card-${ARTIFACT_ID}`);
    expect(within(artCard).getByText("24.0 KB")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith(
      expect.stringContaining(`/artifacts/${ARTIFACT_ID}`),
      expect.anything(),
    );

    fireEvent.click(within(artCard).getByRole("button", { name: /Load Preview/i }));
    expect(
      await within(artCard).findByText(/Large prompt preview/),
    ).toBeInTheDocument();

    // Collapsing root node hides children in both Tree and Waterfall and flags descendant error.
    fireEvent.click(
      screen.getByRole("button", { name: "Collapse customer_support_agent" }),
    );
    expect(screen.queryByTestId(`tree-row-${LLM_SPAN_ID}`)).not.toBeInTheDocument();
    expect(screen.queryByTestId(`timeline-row-${TOOL_SPAN_ID}`)).not.toBeInTheDocument();
    expect(screen.getByTestId(`descendant-error-${ROOT_SPAN_ID}`)).toBeInTheDocument();

    // Expanding root restores both Tree and Waterfall rows.
    fireEvent.click(
      screen.getByRole("button", { name: "Expand customer_support_agent" }),
    );
    expect(screen.getByTestId(`tree-row-${TOOL_SPAN_ID}`)).toBeInTheDocument();
    expect(screen.getByTestId(`timeline-row-${TOOL_SPAN_ID}`)).toBeInTheDocument();
  });

  it("supports keyboard j/k/ArrowLeft/ArrowRight/e navigation across tree rows", async () => {
    const { trace, spans, events, artifacts } = makeSampleBundle();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith(`/api/v1/traces/${TRACE_ID}`)) {
          return new Response(JSON.stringify(trace), { status: 200 });
        }
        if (url.endsWith(`/api/v1/traces/${TRACE_ID}/spans`)) {
          return new Response(JSON.stringify({ trace_id: TRACE_ID, items: spans }), {
            status: 200,
          });
        }
        if (url.endsWith(`/api/v1/traces/${TRACE_ID}/events`)) {
          return new Response(JSON.stringify({ trace_id: TRACE_ID, items: events }), {
            status: 200,
          });
        }
        return new Response(JSON.stringify({ trace_id: TRACE_ID, items: artifacts }), {
          status: 200,
        });
      }),
    );

    render(<TraceDetailWorkbench traceId={TRACE_ID} />);
    await screen.findByTestId("inspector-span-name");

    // Starts on search_customer (index 2). Press k -> generate_support_reply (index 1).
    fireEvent.keyDown(window, { key: "k" });
    expect(screen.getByTestId("inspector-span-name")).toHaveTextContent(
      "generate_support_reply",
    );

    // Press ArrowLeft from child -> jumps up to parent customer_support_agent.
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    expect(screen.getByTestId("inspector-span-name")).toHaveTextContent(
      "customer_support_agent",
    );

    // Press ArrowLeft on expanded parent -> collapses children.
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    expect(screen.queryByTestId(`tree-row-${TOOL_SPAN_ID}`)).not.toBeInTheDocument();

    // Press 'e' -> expands collapsed parent and jumps directly to error span.
    fireEvent.keyDown(window, { key: "e" });
    await waitFor(() => {
      expect(screen.getByTestId("inspector-span-name")).toHaveTextContent(
        "search_customer",
      );
      expect(screen.getByTestId(`tree-row-${TOOL_SPAN_ID}`)).toBeInTheDocument();
    });
  });

  it("renders clean 404 Not Found and error retry states", async () => {
    let return404 = false;
    let failFirst = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        if (failFirst) {
          failFirst = false;
          return new Response(
            JSON.stringify({
              error: { code: "upstream_error", message: "Backend timeout" },
            }),
            { status: 503 },
          );
        }
        if (return404) {
          return new Response(
            JSON.stringify({
              error: { code: "trace_not_found", message: "Trace not found." },
            }),
            { status: 404 },
          );
        }
        return new Response("ok", { status: 200 });
      }),
    );

    render(<TraceDetailWorkbench traceId={TRACE_ID} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Backend timeout");

    return404 = true;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Trace not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Back to Trace Explorer/i })).toHaveAttribute(
      "href",
      "/traces",
    );
  });

  it("downloads sanitized replay bundle from /replay-bundle when clicking Export Replay Artifact", async () => {
    const { trace, spans, events } = makeSampleBundle();
    const bundlePayload = JSON.stringify({
      schema_version: "1.0",
      bundle_id: "01940f2a-9999-7000-8000-000000000001",
      exported_at: "2026-12-28T12:05:00.000Z",
      bundle_sha256: "a".repeat(64),
      redacted: true,
      source_trace: trace,
      inline_artifacts: {},
      dependency_manifest: [],
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}`)) {
        return new Response(JSON.stringify(trace), { status: 200 });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/spans`)) {
        return new Response(JSON.stringify({ trace_id: TRACE_ID, items: spans }), {
          status: 200,
        });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/events`)) {
        return new Response(JSON.stringify({ trace_id: TRACE_ID, items: events }), {
          status: 200,
        });
      }
      if (url.endsWith(`/api/v1/traces/${TRACE_ID}/replay-bundle`)) {
        return new Response(bundlePayload, {
          status: 200,
          headers: {
            "Content-Type": "application/json",
            "Content-Disposition": `attachment; filename="${TRACE_ID}.agentreplay.json"`,
            "X-Bundle-SHA256": "a".repeat(64),
          },
        });
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const createObjectUrlSpy = vi
      .spyOn(URL, "createObjectURL")
      .mockReturnValue("blob:http://localhost:3000/replay-bundle");
    const revokeObjectUrlSpy = vi
      .spyOn(URL, "revokeObjectURL")
      .mockImplementation(() => undefined);
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);

    try {
      render(<TraceDetailWorkbench traceId={TRACE_ID} />);
      const exportBtn = await screen.findByRole("button", {
        name: /Export Replay Artifact/i,
      });

      fireEvent.click(exportBtn);

      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith(
          `/api/agentreplay/api/v1/traces/${TRACE_ID}/replay-bundle`,
          expect.objectContaining({ method: "GET" }),
        );
      });
      await waitFor(() => {
        expect(createObjectUrlSpy).toHaveBeenCalledTimes(1);
        expect(clickSpy).toHaveBeenCalledTimes(1);
        expect(revokeObjectUrlSpy).toHaveBeenCalledTimes(1);
      });
    } finally {
      createObjectUrlSpy.mockRestore();
      revokeObjectUrlSpy.mockRestore();
      clickSpy.mockRestore();
    }
  });
});
