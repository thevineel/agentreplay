import { z } from "zod";

export const SCHEMA_VERSION = "1.0" as const;

export const DEFAULT_BLOCKED_SIDE_EFFECT_TAGS = [
  "payment",
  "email",
  "delete",
  "write_external",
] as const;

export const UUID_REGEX =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[47][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$/;

export const TIMESTAMP_UTC_REGEX =
  /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d{1,9})?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$/;

export const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/;

function isValidCalendarTimestamp(value: string): boolean {
  if (!TIMESTAMP_UTC_REGEX.test(value)) {
    return false;
  }
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})T/);
  if (!match) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const check = new Date(Date.UTC(year, month - 1, day));
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    return false;
  }
  return !Number.isNaN(Date.parse(value));
}

function uniqueNonEmptyStrings(schemaDescription: string) {
  return z
    .array(z.string().min(1))
    .describe(schemaDescription)
    .superRefine((items, ctx) => {
      const seen = new Set<string>();
      for (let i = 0; i < items.length; i += 1) {
        const item = items[i]!;
        if (seen.has(item)) {
          ctx.addIssue({
            code: z.ZodIssueCode.custom,
            path: [i],
            message: `Duplicate entry not allowed: ${JSON.stringify(item)}`,
          });
        }
        seen.add(item);
      }
    });
}

export const SchemaVersionSchema = z.literal(SCHEMA_VERSION);

export const UUIDSchema = z
  .string()
  .regex(UUID_REGEX, "Expected UUIDv4 or UUIDv7 string.");

export const TimestampUTCSchema = z
  .string()
  .refine(
    isValidCalendarTimestamp,
    "Expected valid ISO-8601 UTC timestamp ending in Z or explicit timezone offset.",
  );

export const SHA256HexSchema = z
  .string()
  .regex(SHA256_HEX_REGEX, "Expected 64-character lowercase hex SHA-256 digest.");

export const SpanKindSchema = z.enum([
  "agent",
  "llm",
  "tool",
  "retriever",
  "embedding",
  "chain",
]);

export const ExecutionStatusSchema = z.enum([
  "ok",
  "error",
  "unset",
  "cancelled",
]);

export const DependencySourceSchema = z.enum(["recorded", "mocked", "live"]);

export const ReplayModeSchema = z.enum(["recorded", "hybrid", "live"]);

export type JsonScalar = string | number | boolean | null;
export type JsonValue = JsonScalar | { [key: string]: JsonValue } | JsonValue[];

export const JsonValueSchema: z.ZodType<JsonValue> = z.lazy(() =>
  z.union([
    z.string(),
    z.number(),
    z.boolean(),
    z.null(),
    z.array(JsonValueSchema),
    z.record(z.string(), JsonValueSchema),
  ]),
);

export const AttributeValueSchema = z.union([
  z.string(),
  z.number(),
  z.boolean(),
  z.null(),
  z.array(z.union([z.string(), z.number(), z.boolean(), z.null()])),
  z.record(z.string(), JsonValueSchema),
]);

export const AttributeMapSchema = z.record(z.string(), AttributeValueSchema);

export const ErrorDetailSchema = z
  .object({
    type: z.string().min(1),
    message: z.string().min(1),
    stacktrace: z.string().nullable().optional(),
    retryable: z.boolean(),
  })
  .strict();

export const TokenUsageSchema = z
  .object({
    input_tokens: z.number().int().min(0),
    output_tokens: z.number().int().min(0),
    total_tokens: z.number().int().min(0),
    estimated_cost_usd: z.number().min(0).nullable().optional(),
  })
  .strict();

export const ArtifactRefSchema = z
  .object({
    artifact_id: UUIDSchema,
    object_key: z.string().min(1),
    content_type: z.string().min(1),
    sha256_checksum: SHA256HexSchema,
    size_bytes: z.number().int().min(0),
    redacted: z.boolean(),
  })
  .strict();

export const PayloadValueSchema = z.union([ArtifactRefSchema, JsonValueSchema]);

export const ReplayProvenanceSchema = z
  .object({
    dependency_source: DependencySourceSchema,
    source_span_id: UUIDSchema.nullable(),
  })
  .strict();

export const RedactionSummarySchema = z
  .object({
    redacted: z.boolean(),
    fields_redacted: z.number().int().min(0),
    rules_applied: uniqueNonEmptyStrings("Names of redaction rules executed."),
    strategy: z.string().nullable().optional(),
  })
  .strict();

export const EventSchema = z
  .object({
    event_id: UUIDSchema,
    span_id: UUIDSchema,
    event_type: z.string().min(1),
    timestamp: TimestampUTCSchema,
    payload: PayloadValueSchema,
    attributes: AttributeMapSchema.optional(),
  })
  .strict();

export const SpanSchema = z
  .object({
    span_id: UUIDSchema,
    trace_id: UUIDSchema,
    parent_span_id: UUIDSchema.nullable(),
    kind: SpanKindSchema,
    name: z.string().min(1),
    status: ExecutionStatusSchema,
    started_at: TimestampUTCSchema,
    ended_at: TimestampUTCSchema.nullable(),
    duration_ms: z.number().min(0).nullable(),
    attributes: AttributeMapSchema,
    provider: z.string().min(1).nullable(),
    model: z.string().min(1).nullable(),
    usage: TokenUsageSchema.nullable(),
    input: PayloadValueSchema,
    output: PayloadValueSchema,
    error: ErrorDetailSchema.nullable(),
    events: z.array(EventSchema),
    replay_provenance: ReplayProvenanceSchema,
  })
  .strict()
  .superRefine((span, ctx) => {
    if (span.status === "error" && span.error === null) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["error"],
        message: "Spans with status='error' must provide a non-null 'error' ErrorDetail.",
      });
    }
  });

export const TraceSchema = z
  .object({
    schema_version: SchemaVersionSchema,
    trace_id: UUIDSchema,
    project_id: UUIDSchema,
    session_id: UUIDSchema.nullable(),
    status: ExecutionStatusSchema,
    started_at: TimestampUTCSchema,
    ended_at: TimestampUTCSchema.nullable(),
    root_span_id: UUIDSchema,
    spans: z.array(SpanSchema).min(1),
    resource_attributes: AttributeMapSchema,
    redaction_summary: RedactionSummarySchema,
  })
  .strict();

export const SpanOverrideSchema = z
  .object({
    dependency_source: DependencySourceSchema,
    mock_payload: PayloadValueSchema.optional(),
    reason: z.string().min(1).nullable().optional(),
  })
  .strict()
  .superRefine((override, ctx) => {
    if (override.dependency_source === "mocked" && override.mock_payload === undefined) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["mock_payload"],
        message: "SpanOverride with dependency_source='mocked' must provide 'mock_payload'.",
      });
    }
  });

export const SafetyPolicySchema = z
  .object({
    allow_live_side_effects: z.boolean().default(false),
    approved_live_tools: uniqueNonEmptyStrings(
      "Explicit allowlist of tools permitted to run live.",
    ).default([]),
    blocked_side_effect_tags: uniqueNonEmptyStrings(
      "Side-effect tags unconditionally blocked during replay.",
    ).default([...DEFAULT_BLOCKED_SIDE_EFFECT_TAGS]),
    max_duration_ms: z.number().int().min(1).nullable().optional(),
    max_tokens: z.number().int().min(1).nullable().optional(),
    max_cost_usd: z.number().gt(0).nullable().optional(),
  })
  .strict();

export const ReplayConfigSchema = z
  .object({
    schema_version: SchemaVersionSchema,
    mode: ReplayModeSchema.default("recorded"),
    span_overrides: z.record(z.string(), SpanOverrideSchema),
    safety_policy: SafetyPolicySchema,
  })
  .strict()
  .superRefine((config, ctx) => {
    if (config.mode === "recorded") {
      if (config.safety_policy.allow_live_side_effects) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["safety_policy", "allow_live_side_effects"],
          message: "mode='recorded' forbids safety_policy.allow_live_side_effects=true.",
        });
      }
      for (const [key, override] of Object.entries(config.span_overrides)) {
        if (override.dependency_source === "live") {
          ctx.addIssue({
            code: z.ZodIssueCode.custom,
            path: ["span_overrides", key, "dependency_source"],
            message: `mode='recorded' forbids live override for '${key}'; use 'recorded' or 'mocked'.`,
          });
        }
      }
    }

    if (config.mode === "live") {
      if (
        config.safety_policy.max_duration_ms === undefined ||
        config.safety_policy.max_duration_ms === null
      ) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["safety_policy", "max_duration_ms"],
          message: "mode='live' requires explicit non-null safety_policy.max_duration_ms.",
        });
      }
      if (
        config.safety_policy.max_tokens === undefined ||
        config.safety_policy.max_tokens === null
      ) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["safety_policy", "max_tokens"],
          message: "mode='live' requires explicit non-null safety_policy.max_tokens.",
        });
      }
      if (
        config.safety_policy.max_cost_usd === undefined ||
        config.safety_policy.max_cost_usd === null
      ) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["safety_policy", "max_cost_usd"],
          message: "mode='live' requires explicit non-null safety_policy.max_cost_usd.",
        });
      }
      if (
        config.safety_policy.allow_live_side_effects &&
        config.safety_policy.approved_live_tools.length === 0
      ) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["safety_policy", "approved_live_tools"],
          message:
            "mode='live' with allow_live_side_effects=true requires a non-empty approved_live_tools allowlist.",
        });
      }
    }
  });

export const InlineArtifactEntrySchema = z
  .object({
    content_type: z.string().min(1),
    sha256_checksum: SHA256HexSchema,
    size_bytes: z.number().int().min(0),
    redacted: z.boolean(),
    payload: JsonValueSchema,
  })
  .strict();

export const DependencyManifestItemSchema = z
  .object({
    span_id: UUIDSchema,
    span_name: z.string().min(1),
    kind: SpanKindSchema,
    dependency_source: DependencySourceSchema,
    artifact_id: UUIDSchema.nullable(),
    external_target: z.string().min(1).nullable(),
    side_effect_tags: uniqueNonEmptyStrings("Side-effect tags associated with this dependency."),
    cache_key: z.string().min(1),
  })
  .strict();

export const ReplayArtifactSchema = z
  .object({
    schema_version: SchemaVersionSchema,
    bundle_id: UUIDSchema,
    exported_at: TimestampUTCSchema,
    bundle_sha256: SHA256HexSchema,
    redacted: z.boolean(),
    source_trace: TraceSchema,
    inline_artifacts: z.record(UUIDSchema, InlineArtifactEntrySchema),
    dependency_manifest: z.array(DependencyManifestItemSchema),
  })
  .strict();

export type SpanKind = z.infer<typeof SpanKindSchema>;
export type ExecutionStatus = z.infer<typeof ExecutionStatusSchema>;
export type DependencySource = z.infer<typeof DependencySourceSchema>;
export type ReplayMode = z.infer<typeof ReplayModeSchema>;
export type AttributeValue = z.infer<typeof AttributeValueSchema>;
export type AttributeMap = z.infer<typeof AttributeMapSchema>;
export type ErrorDetail = z.infer<typeof ErrorDetailSchema>;
export type TokenUsage = z.infer<typeof TokenUsageSchema>;
export type ArtifactRef = z.infer<typeof ArtifactRefSchema>;
export type PayloadValue = z.infer<typeof PayloadValueSchema>;
export type ReplayProvenance = z.infer<typeof ReplayProvenanceSchema>;
export type RedactionSummary = z.infer<typeof RedactionSummarySchema>;
export type Event = z.infer<typeof EventSchema>;
export type Span = z.infer<typeof SpanSchema>;
export type Trace = z.infer<typeof TraceSchema>;
export type SpanOverride = z.infer<typeof SpanOverrideSchema>;
export type SafetyPolicy = z.infer<typeof SafetyPolicySchema>;
export type ReplayConfig = z.infer<typeof ReplayConfigSchema>;
export type InlineArtifactEntry = z.infer<typeof InlineArtifactEntrySchema>;
export type DependencyManifestItem = z.infer<typeof DependencyManifestItemSchema>;
export type ReplayArtifact = z.infer<typeof ReplayArtifactSchema>;
