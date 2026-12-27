# AgentReplay Contracts (`v1.0`)

Single source of truth for all schemas shared across the Python SDK, TypeScript SDK, FastAPI backend, and deterministic replay engine.

## Layout

```text
packages/contracts/
├── schemas/                 # JSON Schema Draft 2020-12 (canonical source)
│   ├── common.schema.json
│   ├── event.schema.json
│   ├── span.schema.json
│   ├── trace.schema.json
│   ├── replay-config.schema.json
│   └── replay-artifact.schema.json
├── examples/
│   ├── valid/
│   │   ├── failed-support-trace.json
│   │   ├── recorded-replay-artifact.json
│   │   └── hybrid-replay-config.json
│   └── invalid/
│       ├── bad-trace-missing-fields.json
│       └── unsafe-live-replay-config.json
├── python/                  # agentreplay-contracts (Pydantic v2 + jsonschema/referencing)
└── typescript/              # @agentreplay/contracts (Zod + Ajv 2020-12)
```

## Schema Versioning Rules

- All schemas in this directory are locked to **`"1.0"`** (`schema_version: { "const": "1.0" }`) using **JSON Schema Draft 2020-12**.
- Canonical `$id` URIs share the prefix `https://agentreplay.dev/schemas/1.0/`. Cross-file `$ref` targets use relative filenames (e.g., `common.schema.json#/$defs/UUID`) so validators resolve completely **offline** with zero network fetches.
- **Additive changes only** inside `1.0` — never change required fields, narrow enums, or alter field semantics without bumping the major schema version and updating JSON Schemas, Pydantic v2 models, and Zod schemas together.
- **Zero drift invariant:** Never fork or re-declare contract schemas inside SDKs, backend modules, or frontend apps.

## OpenTelemetry & OpenInference Alignment

| AgentReplay Field | OpenTelemetry / OpenInference Key | Notes |
| :--- | :--- | :--- |
| `trace.trace_id` | OTel `trace_id` | UUIDv4/UUIDv7 canonical ID |
| `trace.resource_attributes` | OTel Resource attributes | `service.name`, `service.version`, `deployment.environment` |
| `span.span_id` / `parent_span_id` | OTel `span_id` / `parent_span_id` | `parent_span_id: null` marks root span |
| `span.kind` | `openinference.span.kind` | `agent`, `llm`, `tool`, `retriever`, `embedding`, `chain` |
| `span.status` | OTel `SpanStatusCode` | `ok`, `error`, `unset`, plus `cancelled` |
| `span.provider` / `span.model` | `llm.provider` / `llm.model_name` | Model provider and identifier |
| `span.usage.input_tokens` | `llm.token_count.prompt` | Non-negative integer |
| `span.usage.output_tokens` | `llm.token_count.completion` | Non-negative integer |
| `span.usage.total_tokens` | `llm.token_count.total` | Non-negative integer |
| `span.attributes["tool.name"]` | `tool.name` | Tool identifier used for allowlist checks |
| `span.attributes["agentreplay.side_effect_tags"]` | Custom extension | Checked against `safety_policy.blocked_side_effect_tags` |

## Replay Safety & Provenance

- Every span records `replay_provenance` (`dependency_source`: `recorded` | `mocked` | `live`, `source_span_id`).
- `recorded` (Mode A) is the default: forbids `allow_live_side_effects: true` and `live` span overrides.
- `mocked` overrides must explicitly supply `mock_payload`.
- `live` (Mode C) requires non-null `max_duration_ms`, `max_tokens`, and `max_cost_usd`; setting `allow_live_side_effects: true` additionally requires a non-empty `approved_live_tools` allowlist.
- Default `blocked_side_effect_tags`: `["payment", "email", "delete", "write_external"]`.

## Running the Validators

### Python (`jsonschema` Draft 2020-12 + Pydantic v2)

```bash
uv run --no-project --with-editable packages/contracts/python agentreplay-validate-contracts
```

### TypeScript (`Ajv 2020-12` + `Zod` + `tsc`)

```bash
cd packages/contracts/typescript
pnpm install --ignore-workspace
pnpm run test
```

> If `pnpm` v12 pauses on `ERR_PNPM_IGNORED_BUILDS` for `esbuild`, `tsx` works with its prebuilt binary directly (`pnpm run test`), or run `pnpm approve-builds`.

Both commands validate every fixture under `examples/valid/` (must pass) and `examples/invalid/` (must fail), exiting non-zero on any mismatch.
