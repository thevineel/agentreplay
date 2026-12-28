import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TraceExplorer } from "@/components/traces/TraceExplorer";
import type { TraceListResponse, TraceSummaryItem } from "@/lib/types";

const pushMock = vi.fn();
const replaceMock = vi.fn();
let currentSearch = "";

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
    replace: (href: string, opts?: unknown) => {
      replaceMock(href, opts);
      const queryIndex = href.indexOf("?");
      currentSearch = queryIndex >= 0 ? href.slice(queryIndex + 1) : "";
    },
  }),
  useSearchParams: () => new URLSearchParams(currentSearch),
}));

function makeTrace(
  idx: number,
  overrides: Partial<TraceSummaryItem> = {},
): TraceSummaryItem {
  const hex = idx.toString(16).padStart(12, "0");
  return {
    trace_id: `01940f2a-2222-7000-8000-${hex}`,
    project_id: "01940f2a-0000-7000-8000-000000000001",
    session_id: "01940f2a-9999-7000-8000-000000000001",
    status: idx % 2 === 0 ? "error" : "ok",
    started_at: new Date(Date.now() - idx * 60_000).toISOString(),
    ended_at: new Date(Date.now() - idx * 60_000 + 450).toISOString(),
    duration_ms: 450 + idx * 10,
    root_span_id: `01940f2a-3333-7000-8000-${hex}`,
    root_name: idx % 2 === 0 ? `failing_agent_${idx}` : `healthy_agent_${idx}`,
    models: [idx % 2 === 0 ? "gpt-4o-mini" : "gemini-2.5-flash"],
    error_preview:
      idx % 2 === 0
        ? { type: "TimeoutError", message: `CRM timeout on trace ${idx}` }
        : null,
    span_count: 3,
    error_count: idx % 2 === 0 ? 1 : 0,
    total_tokens: 400 + idx * 15,
    estimated_cost_usd: 0.0002,
    resource_attributes: {},
    redaction_summary: { redacted: true, fields_redacted: 0 },
    created_at: new Date(Date.now() - idx * 60_000).toISOString(),
    ...overrides,
  };
}

describe("TraceExplorer", () => {
  beforeEach(() => {
    pushMock.mockReset();
    replaceMock.mockReset();
    currentSearch = "";
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("syncs status filters to URL, appends cursor pages without duplicates, and keeps MonoId click-safe", async () => {
    const trace1 = makeTrace(1, { status: "ok", root_name: "healthy_agent_1" });
    const trace2 = makeTrace(2, { status: "error", root_name: "failing_agent_2" });
    const trace3 = makeTrace(3, { status: "error", root_name: "failing_agent_3" });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      const status = url.searchParams.get("status");
      const cursor = url.searchParams.get("cursor");

      let body: TraceListResponse;
      if (status === "error" && cursor === "cursor-p2") {
        // Include trace2 again intentionally to test duplicate suppression.
        body = { items: [trace2, trace3], next_cursor: null, has_more: false };
      } else if (status === "error") {
        body = { items: [trace2], next_cursor: "cursor-p2", has_more: true };
      } else {
        body = { items: [trace1, trace2], next_cursor: null, has_more: false };
      }

      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    const { rerender } = render(<TraceExplorer />);

    expect(await screen.findByText("healthy_agent_1")).toBeInTheDocument();
    expect(screen.getByText("failing_agent_2")).toBeInTheDocument();
    expect(screen.getByText(/TimeoutError: CRM timeout on trace 2/)).toBeInTheDocument();

    // Clicking MonoId copy button must NOT trigger row navigation.
    fireEvent.click(screen.getByRole("button", { name: `Copy ID ${trace2.trace_id}` }));
    expect(writeTextMock).toHaveBeenCalledWith(trace2.trace_id);
    expect(pushMock).not.toHaveBeenCalled();

    // Changing status filter commits URL param and re-renders with updated searchParams.
    fireEvent.change(screen.getByLabelText("Filter by status"), {
      target: { value: "error" },
    });
    expect(replaceMock).toHaveBeenCalledWith("/traces?status=error", { scroll: false });
    rerender(<TraceExplorer />);

    await waitFor(() => {
      expect(screen.queryByText("healthy_agent_1")).not.toBeInTheDocument();
      expect(screen.getByText("failing_agent_2")).toBeInTheDocument();
    });

    // Click Load more -> appends trace3 without duplicating trace2.
    const loadMoreBtn = await screen.findByRole("button", { name: "Load more" });
    fireEvent.click(loadMoreBtn);

    expect(await screen.findByText("failing_agent_3")).toBeInTheDocument();
    expect(screen.getAllByTestId("trace-row")).toHaveLength(2);
    expect(screen.getByTestId("loaded-trace-count")).toHaveTextContent("2 loaded");
  });

  it("supports /, j/k, ArrowDown/Up, Enter, and Escape keyboard navigation", async () => {
    const trace1 = makeTrace(1, { root_name: "agent_alpha" });
    const trace2 = makeTrace(2, { root_name: "agent_beta" });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({ items: [trace1, trace2], next_cursor: null, has_more: false }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(<TraceExplorer />);
    expect(await screen.findByText("agent_alpha")).toBeInTheDocument();

    // "/" focuses search input, Escape blurs it.
    fireEvent.keyDown(window, { key: "/" });
    const searchInput = screen.getByLabelText("Search traces");
    await waitFor(() => {
      expect(document.activeElement).toBe(searchInput);
    });
    fireEvent.keyDown(searchInput, { key: "Escape" });
    expect(document.activeElement).not.toBe(searchInput);

    // j moves to row 0, j again moves to row 1, k moves back to row 0, ArrowDown moves to row 1.
    fireEvent.keyDown(window, { key: "j" });
    let rows = screen.getAllByTestId("trace-row");
    expect(rows[0]).toHaveAttribute("data-selected", "true");
    expect(rows[1]).toHaveAttribute("data-selected", "false");

    fireEvent.keyDown(window, { key: "j" });
    rows = screen.getAllByTestId("trace-row");
    expect(rows[1]).toHaveAttribute("data-selected", "true");

    fireEvent.keyDown(window, { key: "k" });
    rows = screen.getAllByTestId("trace-row");
    expect(rows[0]).toHaveAttribute("data-selected", "true");

    fireEvent.keyDown(window, { key: "ArrowDown" });
    fireEvent.keyDown(window, { key: "Enter" });
    expect(pushMock).toHaveBeenCalledWith(`/traces/${trace2.trace_id}`);
  });

  it("renders filtered zero-match empty state and error retry recovery", async () => {
    currentSearch = "status=error";
    let failFirst = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        if (failFirst) {
          failFirst = false;
          return new Response(
            JSON.stringify({
              error: { code: "upstream_error", message: "Postgres connection timeout" },
            }),
            { status: 503, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({ items: [], next_cursor: null, has_more: false }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    const { rerender } = render(<TraceExplorer />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Postgres connection timeout");
    expect(screen.queryByText("No traces recorded yet")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No traces match your filters")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Reset filters" })[0]!);
    expect(replaceMock).toHaveBeenCalledWith("/traces", { scroll: false });
    rerender(<TraceExplorer />);
    expect(await screen.findByText("No traces recorded yet")).toBeInTheDocument();
  });
});
