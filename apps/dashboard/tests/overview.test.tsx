import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OverviewPage from "@/app/page";
import type { TraceOverviewSummary } from "@/lib/types";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
  }),
}));

function makeSummary(overrides: Partial<TraceOverviewSummary> = {}): TraceOverviewSummary {
  return {
    window: "24h",
    window_start: "2026-12-27T13:00:00Z",
    window_end: "2026-12-28T13:00:00Z",
    total_traces: 30,
    error_traces: 6,
    error_rate: 0.2,
    p50_duration_ms: 420.4,
    p95_duration_ms: 1280.9,
    total_tokens: 14500,
    estimated_cost_usd: 0.0184,
    recent_failures: [
      {
        trace_id: "01940f2a-1111-7000-8000-000000000001",
        root_name: "customer_support_agent",
        error_type: "TimeoutError",
        error_message: "CRM lookup exceeded 5000ms deadline",
        duration_ms: 1280.9,
        started_at: new Date().toISOString(),
      },
    ],
    ...overrides,
  };
}

function mockOverviewFetch(
  summaryHandler: (windowParam: string) => TraceOverviewSummary | Response,
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/health")) {
      return new Response(
        JSON.stringify({ status: "ok", service: "agentreplay-api", environment: "local" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith("/ready")) {
      return new Response(
        JSON.stringify({ status: "ready", checks: { postgres: "ok", redis: "ok", s3: "ok" } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.includes("/api/v1/traces/summary")) {
      const parsed = new URL(url, "http://localhost");
      const win = parsed.searchParams.get("window") ?? "24h";
      const result = summaryHandler(win);
      if (result instanceof Response) {
        return result;
      }
      return new Response(JSON.stringify(result), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response("Not found", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("OverviewPage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders KPI cards with tabular metrics, error-rate highlight, and recent failures", async () => {
    mockOverviewFetch(() => makeSummary());

    render(<OverviewPage />);

    expect(await screen.findByTestId("kpi-trace-volume")).toHaveTextContent("30");

    const errorRateEl = screen.getByTestId("kpi-error-rate");
    expect(errorRateEl).toHaveTextContent("20.0%");
    expect(errorRateEl.className).toContain("text-[#EF4444]");

    expect(screen.getByTestId("kpi-latency")).toHaveTextContent("420 ms");
    expect(screen.getByText(/p95: 1,281 ms/)).toBeInTheDocument();
    expect(screen.getByTestId("kpi-tokens")).toHaveTextContent("14,500");
    expect(screen.getByText(/\$0\.0184/)).toBeInTheDocument();

    const failureRows = screen.getAllByTestId("recent-failure-row");
    expect(failureRows).toHaveLength(1);
    expect(screen.getByText("customer_support_agent")).toBeInTheDocument();
    expect(screen.getByText(/TimeoutError: CRM lookup exceeded/)).toBeInTheDocument();

    const inspectLink = screen.getByRole("link", { name: /^Inspect$/i });
    expect(inspectLink).toHaveAttribute(
      "href",
      "/traces/01940f2a-1111-7000-8000-000000000001",
    );
    const reproduceLink = screen.getByRole("link", { name: /^Reproduce$/i });
    expect(reproduceLink).toHaveAttribute(
      "href",
      "/replay?traceId=01940f2a-1111-7000-8000-000000000001",
    );
  });

  it("re-fetches when toggling 7d/30d window and renders healthy green state at 0% error rate", async () => {
    const fetchMock = mockOverviewFetch((win) =>
      win === "7d"
        ? makeSummary({
            window: "7d",
            total_traces: 95,
            error_traces: 0,
            error_rate: 0,
            recent_failures: [],
          })
        : makeSummary({ window: win as "24h" | "7d" | "30d" }),
    );

    render(<OverviewPage />);
    expect(await screen.findByTestId("kpi-trace-volume")).toHaveTextContent("30");

    fireEvent.click(screen.getByRole("button", { name: "7d" }));

    await waitFor(() => {
      expect(screen.getByTestId("kpi-trace-volume")).toHaveTextContent("95");
    });

    const errorRateEl = screen.getByTestId("kpi-error-rate");
    expect(errorRateEl).toHaveTextContent("0.0%");
    expect(errorRateEl.className).toContain("text-[#10B981]");
    expect(screen.getByText("No failed traces in the last 7d")).toBeInTheDocument();

    const summaryCalls = fetchMock.mock.calls.filter(([u]) =>
      String(u).includes("/api/v1/traces/summary"),
    );
    expect(summaryCalls.map(([u]) => String(u))).toEqual([
      "/api/agentreplay/api/v1/traces/summary?window=24h",
      "/api/agentreplay/api/v1/traces/summary?window=7d",
    ]);
  });

  it("shows API error state with Retry and recovers on retry", async () => {
    let failNext = true;
    mockOverviewFetch(() => {
      if (failNext) {
        failNext = false;
        return new Response(
          JSON.stringify({
            error: {
              code: "missing_api_key",
              message: "Authorization header is required.",
            },
          }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        );
      }
      return makeSummary();
    });

    render(<OverviewPage />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Unable to load trace summary");
    expect(screen.getByRole("link", { name: "Configure API Key" })).toHaveAttribute(
      "href",
      "/settings",
    );

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByTestId("kpi-trace-volume")).toHaveTextContent("30");
  });
});
