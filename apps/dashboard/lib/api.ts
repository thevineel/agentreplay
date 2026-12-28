import type {
  BackendErrorEnvelope,
  HealthResponse,
  ReadinessResponse,
  SummaryWindow,
  TraceArtifactsResponse,
  TraceEventsResponse,
  TraceListParams,
  TraceListResponse,
  TraceOverviewSummary,
  TraceSpansResponse,
  TraceSummaryItem,
} from "@/lib/types";

const LOCAL_KEY_STORAGE = "agentreplay.local_api_key";

export class AgentReplayAPIError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly details: unknown;
  public readonly requestId: string | undefined;

  constructor(options: {
    status: number;
    code: string;
    message: string;
    details?: unknown;
    requestId?: string;
  }) {
    super(options.message);
    this.name = "AgentReplayAPIError";
    this.status = options.status;
    this.code = options.code;
    this.details = options.details;
    this.requestId = options.requestId;
  }
}

export function getLocalWorkspaceApiKey(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const val = window.sessionStorage.getItem(LOCAL_KEY_STORAGE);
    return val && val.trim().length > 0 ? val.trim() : null;
  } catch {
    return null;
  }
}

export function setLocalWorkspaceApiKey(key: string | null): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    if (!key || !key.trim()) {
      window.sessionStorage.removeItem(LOCAL_KEY_STORAGE);
    } else {
      window.sessionStorage.setItem(LOCAL_KEY_STORAGE, key.trim());
    }
  } catch {
    // Ignore restricted storage contexts.
  }
}

function buildQueryString(params?: TraceListParams): string {
  if (!params) {
    return "";
  }
  const search = new URLSearchParams();
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  if (params.cursor) search.set("cursor", params.cursor);
  if (params.status) search.set("status", params.status);
  if (params.session_id) search.set("session_id", params.session_id);
  if (params.model) search.set("model", params.model);
  if (params.search) search.set("search", params.search);
  if (params.started_after) search.set("started_after", params.started_after);
  if (params.started_before) search.set("started_before", params.started_before);
  if (params.min_duration_ms !== undefined) {
    search.set("min_duration_ms", String(params.min_duration_ms));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

function isErrorEnvelope(val: unknown): val is BackendErrorEnvelope {
  if (typeof val !== "object" || val === null || !("error" in val)) {
    return false;
  }
  const errObj = (val as { error: unknown }).error;
  return (
    typeof errObj === "object" &&
    errObj !== null &&
    "code" in errObj &&
    "message" in errObj
  );
}

export class AgentReplayClient {
  private readonly baseUrl: string;

  constructor(baseUrl = "/api/agentreplay") {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }
    const localKey = getLocalWorkspaceApiKey();
    if (localKey && !headers.has("x-agentreplay-api-key")) {
      headers.set("x-agentreplay-api-key", localKey);
    }

    let response: Response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        ...init,
        headers,
        cache: "no-store",
      });
    } catch (err) {
      throw new AgentReplayAPIError({
        status: 503,
        code: "network_error",
        message:
          err instanceof Error ? err.message : "Failed to reach AgentReplay API proxy.",
      });
    }

    const text = await response.text();
    let parsed: unknown = null;
    if (text.length > 0) {
      try {
        parsed = JSON.parse(text) as unknown;
      } catch {
        parsed = text;
      }
    }

    if (!response.ok) {
      if (isErrorEnvelope(parsed)) {
        throw new AgentReplayAPIError({
          status: response.status,
          code: String(parsed.error.code),
          message: String(parsed.error.message),
          details: parsed.error.details,
          requestId: parsed.error.request_id,
        });
      }
      throw new AgentReplayAPIError({
        status: response.status,
        code: "http_error",
        message: `AgentReplay API request failed with HTTP ${response.status}.`,
        details: parsed,
      });
    }

    return parsed as T;
  }

  async getHealth(): Promise<HealthResponse> {
    return this.request<HealthResponse>("/health");
  }

  async getReady(): Promise<ReadinessResponse> {
    return this.request<ReadinessResponse>("/ready");
  }

  async getTracesSummary(window: SummaryWindow = "24h"): Promise<TraceOverviewSummary> {
    const qs = new URLSearchParams({ window }).toString();
    return this.request<TraceOverviewSummary>(`/api/v1/traces/summary?${qs}`);
  }

  async listTraces(params?: TraceListParams): Promise<TraceListResponse> {
    const qs = buildQueryString(params);
    return this.request<TraceListResponse>(`/api/v1/traces${qs}`);
  }

  async getTrace(traceId: string): Promise<TraceSummaryItem> {
    return this.request<TraceSummaryItem>(`/api/v1/traces/${encodeURIComponent(traceId)}`);
  }

  async getTraceSpans(traceId: string): Promise<TraceSpansResponse> {
    return this.request<TraceSpansResponse>(
      `/api/v1/traces/${encodeURIComponent(traceId)}/spans`,
    );
  }

  async getTraceEvents(traceId: string): Promise<TraceEventsResponse> {
    return this.request<TraceEventsResponse>(
      `/api/v1/traces/${encodeURIComponent(traceId)}/events`,
    );
  }

  async getTraceArtifacts(traceId: string): Promise<TraceArtifactsResponse> {
    return this.request<TraceArtifactsResponse>(
      `/api/v1/traces/${encodeURIComponent(traceId)}/artifacts`,
    );
  }

  async getArtifactContent<T = unknown>(traceId: string, artifactId: string): Promise<T> {
    return this.request<T>(
      `/api/v1/traces/${encodeURIComponent(traceId)}/artifacts/${encodeURIComponent(artifactId)}`,
    );
  }

  async downloadReplayBundle(traceId: string): Promise<{
    filename: string;
    content: string;
    sha256: string | null;
  }> {
    const headers = new Headers();
    headers.set("Accept", "application/json");
    const localKey = getLocalWorkspaceApiKey();
    if (localKey) {
      headers.set("x-agentreplay-api-key", localKey);
    }

    const response = await fetch(
      `${this.baseUrl}/api/v1/traces/${encodeURIComponent(traceId)}/replay-bundle`,
      {
        method: "GET",
        cache: "no-store",
        headers,
      },
    );

    const content = await response.text();
    if (!response.ok) {
      let body: unknown = null;
      if (content) {
        try {
          body = JSON.parse(content) as unknown;
        } catch {
          body = null;
        }
      }
      if (isErrorEnvelope(body)) {
        throw new AgentReplayAPIError({
          status: response.status,
          code: body.error.code,
          message: body.error.message,
          details: body.error.details,
          requestId: body.error.request_id,
        });
      }
      throw new AgentReplayAPIError({
        status: response.status,
        code: "HTTP_ERROR",
        message: `Request failed with status ${response.status}`,
      });
    }

    const disposition = response.headers.get("content-disposition") ?? "";
    const match = /filename="([^"]+)"/.exec(disposition);
    const filename = match?.[1] ?? `${traceId}.agentreplay.json`;
    const sha256 = response.headers.get("x-bundle-sha256");
    return { filename, content, sha256 };
  }
}

export const apiClient = new AgentReplayClient();
