import type { ExecutionStatus, TraceListParams } from "@/lib/types";

export interface TraceFilterState {
  q: string;
  status: "" | ExecutionStatus;
  model: string;
  session_id: string;
  min_duration_ms: string;
  from: string;
  to: string;
}

export const EMPTY_TRACE_FILTERS: TraceFilterState = {
  q: "",
  status: "",
  model: "",
  session_id: "",
  min_duration_ms: "",
  from: "",
  to: "",
};

const VALID_STATUSES = new Set<ExecutionStatus>(["ok", "error", "unset", "cancelled"]);
const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function parseTraceFilters(
  params: Pick<URLSearchParams, "get">,
): TraceFilterState {
  const rawStatus = params.get("status")?.trim() ?? "";
  const status = VALID_STATUSES.has(rawStatus as ExecutionStatus)
    ? (rawStatus as ExecutionStatus)
    : "";

  return {
    q: params.get("q") ?? "",
    status,
    model: params.get("model") ?? "",
    session_id: params.get("session_id") ?? "",
    min_duration_ms: params.get("min_duration_ms") ?? "",
    from: params.get("from") ?? "",
    to: params.get("to") ?? "",
  };
}

export function serializeTraceFilters(filters: TraceFilterState): string {
  const next = new URLSearchParams();
  if (filters.q.trim()) next.set("q", filters.q.trim());
  if (filters.status) next.set("status", filters.status);
  if (filters.model.trim()) next.set("model", filters.model.trim());
  if (filters.session_id.trim()) next.set("session_id", filters.session_id.trim());
  if (filters.min_duration_ms.trim()) {
    next.set("min_duration_ms", filters.min_duration_ms.trim());
  }
  if (filters.from.trim()) next.set("from", filters.from.trim());
  if (filters.to.trim()) next.set("to", filters.to.trim());
  return next.toString();
}

export function hasActiveTraceFilters(filters: TraceFilterState): boolean {
  return (
    filters.q.trim().length > 0 ||
    filters.status !== "" ||
    filters.model.trim().length > 0 ||
    filters.session_id.trim().length > 0 ||
    filters.min_duration_ms.trim().length > 0 ||
    filters.from.trim().length > 0 ||
    filters.to.trim().length > 0
  );
}

export function toTraceListParams(
  filters: TraceFilterState,
  options: { limit?: number; cursor?: string | null } = {},
): TraceListParams {
  const params: TraceListParams = {
    limit: options.limit ?? 25,
  };
  if (options.cursor) params.cursor = options.cursor;
  if (filters.status) params.status = filters.status;
  if (filters.model.trim()) params.model = filters.model.trim();
  if (filters.q.trim()) params.search = filters.q.trim();

  const session = filters.session_id.trim();
  if (session && UUID_PATTERN.test(session)) {
    params.session_id = session;
  } else if (session && !params.search) {
    // Allow prefix/text search fallback when user types a partial session ID.
    params.search = session;
  }

  const minDurRaw = filters.min_duration_ms.trim();
  if (minDurRaw) {
    const parsedDur = Number(minDurRaw);
    if (!Number.isNaN(parsedDur) && parsedDur >= 0) {
      params.min_duration_ms = parsedDur;
    }
  }

  if (filters.from.trim()) {
    const parsedFrom = Date.parse(filters.from.trim());
    if (!Number.isNaN(parsedFrom)) {
      params.started_after = new Date(parsedFrom).toISOString();
    }
  }
  if (filters.to.trim()) {
    const parsedTo = Date.parse(filters.to.trim());
    if (!Number.isNaN(parsedTo)) {
      params.started_before = new Date(parsedTo).toISOString();
    }
  }

  return params;
}
