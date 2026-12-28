import type {
  ArtifactRef,
  DependencySource,
  ErrorDetail,
  ExecutionStatus,
  RedactionSummary,
  ReplayArtifact,
  ReplayConfig,
  ReplayMode,
  ReplayProvenance,
  SpanKind,
  TokenUsage,
} from "@agentreplay/contracts";

export type {
  ArtifactRef,
  DependencySource,
  ErrorDetail,
  ExecutionStatus,
  RedactionSummary,
  ReplayArtifact,
  ReplayConfig,
  ReplayMode,
  ReplayProvenance,
  SpanKind,
  TokenUsage,
};

export interface HealthResponse {
  status: string;
  service: string;
  environment: string;
}

export interface ReadinessChecks {
  postgres: string;
  redis: string;
  s3: string;
}

export interface ReadinessResponse {
  status: "ready" | "degraded" | string;
  checks: ReadinessChecks;
}

export interface BackendErrorBody {
  code: string;
  message: string;
  details?: unknown;
  request_id?: string;
}

export interface BackendErrorEnvelope {
  error: BackendErrorBody;
}

export interface TraceErrorPreview {
  type: string;
  message: string;
}

export type SummaryWindow = "24h" | "7d" | "30d";

export interface RecentFailureItem {
  trace_id: string;
  root_name: string | null;
  error_type: string | null;
  error_message: string | null;
  duration_ms: number | null;
  started_at: string;
}

export interface TraceOverviewSummary {
  window: SummaryWindow;
  window_start: string;
  window_end: string;
  total_traces: number;
  error_traces: number;
  error_rate: number;
  p50_duration_ms: number | null;
  p95_duration_ms: number | null;
  total_tokens: number;
  estimated_cost_usd: number | null;
  recent_failures: RecentFailureItem[];
}

export interface TraceSummaryItem {
  trace_id: string;
  project_id: string;
  session_id: string | null;
  status: ExecutionStatus;
  started_at: string;
  ended_at: string | null;
  duration_ms: number | null;
  root_span_id: string;
  root_name?: string | null;
  models?: string[];
  error_preview?: TraceErrorPreview | null;
  span_count: number;
  error_count: number;
  total_tokens: number;
  estimated_cost_usd: number | null;
  resource_attributes: Record<string, unknown>;
  redaction_summary: Partial<RedactionSummary> & Record<string, unknown>;
  created_at: string;
}

export interface TraceListResponse {
  items: TraceSummaryItem[];
  next_cursor: string | null;
  has_more: boolean;
}

export interface TraceListParams {
  limit?: number;
  cursor?: string | null;
  status?: ExecutionStatus;
  session_id?: string;
  model?: string;
  search?: string;
  started_after?: string;
  started_before?: string;
  min_duration_ms?: number;
}

export interface SpanRecordItem {
  span_id: string;
  trace_id: string;
  parent_span_id: string | null;
  kind: SpanKind;
  name: string;
  status: ExecutionStatus;
  provider: string | null;
  model: string | null;
  started_at: string;
  ended_at: string | null;
  duration_ms: number | null;
  attributes: Record<string, unknown>;
  input: unknown;
  output: unknown;
  usage: Partial<TokenUsage> | null;
  error: Partial<ErrorDetail> | null;
  replay_provenance: Partial<ReplayProvenance> & Record<string, unknown>;
}

export interface TraceSpansResponse {
  trace_id: string;
  items: SpanRecordItem[];
}

export interface EventRecordItem {
  event_id: string;
  span_id: string;
  event_type: string;
  timestamp: string;
  payload: unknown;
  attributes: Record<string, unknown>;
}

export interface TraceEventsResponse {
  trace_id: string;
  items: EventRecordItem[];
}

export interface ArtifactMetadataItem {
  artifact_id: string;
  span_id: string;
  object_key: string;
  content_type: string;
  sha256_checksum: string;
  size_bytes: number;
  redacted: boolean;
  created_at: string;
}

export interface TraceArtifactsResponse {
  trace_id: string;
  items: ArtifactMetadataItem[];
}
