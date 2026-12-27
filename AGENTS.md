# AgentReplay — Repository Governance & Agent Instructions

AgentReplay is an open-source Python + TypeScript AI-agent observability and deterministic replay platform. Every human contributor and AI coding agent working in this repository MUST follow these non-negotiable invariants.

## 1. Architecture
- **Monorepo:** All apps, SDKs, contracts, replay engine, infrastructure, tests, and docs live in this single repository.
- **Modular monolith backend:** Build the backend as a modular monolith with clean internal boundaries. Do **not** split into microservices.
- **Local-first:** Local development and offline execution must work out of the box with Docker Compose (`infrastructure/compose/`), PostgreSQL, Redis, and MinIO (S3-compatible) — no mandatory cloud dependency.

## 2. Single Source of Truth
- `packages/contracts/` (`schemas/` and `examples/`) is the single source of truth for all event, span, trace, and replay schemas.
- All schemas MUST align with **OpenTelemetry** and **OpenInference** conventions.
- Never duplicate, hand-fork, or drift schema definitions across `packages/python-sdk`, `packages/typescript-sdk`, `packages/replay-engine`, `apps/`, or `backend/`. Generate or validate language bindings directly from `packages/contracts/`.

## 3. Security
- **SDK-side redaction before transport:** Sensitive payloads, secrets, tokens, and PII must be redacted in the SDK before leaving the instrumented process.
- **No raw API keys stored:** Never persist plaintext API keys in databases, logs, traces, or replay artifacts. Store cryptographic hashes only.
- **Tenant isolation:** Enforce explicit tenant scoping on every database query, cache key, and object-storage prefix.

## 4. Replay Safety
- **Mode A (Recorded/Offline) is the default:** Replays must default to deterministic recorded/offline execution.
- **No silent external side effects:** Never silently execute external HTTP mutations, payments, emails, webhooks, message sends, or deletions during replay. Any live execution requires explicit opt-in mode and guardrails.

## 5. External Code Drops
- Core packages may be generated externally (e.g., in Google AI Studio) and unzipped into `packages/` or `apps/`.
- Always respect existing folder contracts, workspace configs (`pyproject.toml`, `pnpm-workspace.yaml`), and `packages/contracts/` schemas.
- Validate every drop with linters, typecheckers, and tests (`make lint`, `make typecheck`, `make test`) before committing or merging.

## Workspace Layout
- `apps/api`, `apps/worker`, `apps/dashboard` — deployable application surfaces
- `packages/python-sdk`, `packages/typescript-sdk`, `packages/replay-engine`, `packages/contracts/{schemas,examples}` — shared libraries and contracts
- `backend`, `integrations`, `infrastructure/{compose,migrations}`, `examples`, `tests`, `docs/{architecture,replay}`, `.github/workflows`, `.agent/rules`

See `.agent/rules/agentreplay-invariants.md` for the mirrored rule file.
