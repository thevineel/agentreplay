# AgentReplay Non-Negotiable Invariants

> Mirrored from `AGENTS.md`. Treat every rule below as a hard constraint across all code generation, refactors, reviews, and external code drops.

1. **Architecture**
   - Keep this repository as a **monorepo**.
   - Keep the backend a **modular monolith** — do **not** introduce microservices.
   - Preserve **local-first** operation (local Docker Compose + `.env` workflow with no mandatory cloud service).

2. **Single Source of Truth (`packages/contracts/`)**
   - `packages/contracts/` defines all schemas and canonical examples, aligned with **OpenTelemetry** and **OpenInference**.
   - Never duplicate or drift schemas across Python (`packages/python-sdk`, `packages/replay-engine`, `apps/api`, `apps/worker`, `backend`), TypeScript (`packages/typescript-sdk`, `apps/dashboard`), or backend code.

3. **Security**
   - Perform **SDK-side redaction before transport** — never send unredacted secrets/credentials over the wire.
   - **Never store raw API keys** — store hashes only.
   - Enforce **tenant isolation on every DB query** (and on cache keys / S3 object prefixes).

4. **Replay Safety**
   - **Mode A (Recorded/Offline) is the default** replay mode.
   - **Never silently execute external side effects**, payments, emails, or deletions during replay.

5. **External Code Drops**
   - Core packages may be generated in Google AI Studio and unzipped into `packages/` or `apps/`.
   - Always preserve existing folder contracts and workspace manifests (`pyproject.toml`, `package.json`, `pnpm-workspace.yaml`).
   - Run linters, typechecks, and tests after every drop before accepting changes.
