# M3.2 PostgreSQL Persistence Implementation Plan

> **For agentic workers:** Execute this plan inline with test-first slices. Do not commit; the user explicitly forbids commits and pushes.

**Goal:** Add PostgreSQL-backed workflow/step state and append-only events without starting scheduling or execution.

**Architecture:** `agentrix-core` owns typed workflow and step statuses plus transition validation. `agentrix-coordinator` owns SQLx pools, embedded migrations, transaction/repository logic, and create/read HTTP routes. State transitions lock the workflow row, check expected versions, update state and append sequenced events in one transaction; step mutations lock the parent first so event ordering is serialized.

**Tech Stack:** Rust stable, SQLx 0.8.6, Tokio, Axum, Serde, PostgreSQL, thiserror, tracing.

**Spec:** User-provided Agentrix M3.2 specification; architecture baseline in `docs/EXECUTION_MODEL.md` and `docs/API_DESIGN.md`.

## Decisions and constraints

- Keep `AGENTRIX_PERSISTENCE_MODE=stateless` as the default; require explicit `postgres` mode and a database URL. A URL without explicit Postgres mode is a configuration error, never a memory fallback.
- Use SQLx runtime-checked parameterized queries plus required PostgreSQL integration tests; embed migrations in the binary and run them by default.
- Same-state transitions are no-ops with no version/event change. Stale versions on actual changes conflict.
- Workflow step names are unique per run; supplied duplicate step IDs are rejected. Event sequence, not timestamp, defines order.
- API creates and reads workflow metadata, but does not expose transition mutation. It omits persisted input/output payloads from HTTP responses to avoid reflecting possible credentials.
- Integration tests require `AGENTRIX_TEST_DATABASE_URL` targeting a database named `agentrix_test` or a unique `agentrix_test_*` disposable database. Each test uses and cleans a unique schema; missing DB configuration fails clearly rather than skipping.
- Keep the coordinator loopback-only. No worker, scheduler, retry, lease, or Python/Rust protocol work.
- **Ruling:** Use SQLx 0.8.x instead of current 0.9.x — the repository declares Rust 1.85, while the 0.9 line requires newer Rust; 0.8.6 preserves the declared minimum.
- **Ruling:** Do not commit intermediate slices — the user explicitly said not to commit or push.

## Files and ownership

- `crates/agentrix-core/src/workflow.rs`, `lib.rs`: statuses, transition matrix, transition errors.
- `crates/agentrix-coordinator/migrations/0001_workflow_state.sql`: constrained workflow, step, and event schema.
- `crates/agentrix-coordinator/src/persistence/{mod,pool,models,repository,errors}.rs`: DB lifecycle, embedded migration handling, typed rows, mapping, and transactional repository.
- `crates/agentrix-coordinator/src/config.rs`, `app.rs`, `health.rs`, `errors.rs`, `main.rs`: explicit persistence config, bounded payloads, HTTP APIs, readiness, startup failure behavior.
- `crates/agentrix-core/tests/workflow_states.rs` and `crates/agentrix-coordinator/tests/postgres_integration.rs`: domain and isolated database-backed tests.
- `.github/workflows/ci.yml`: PostgreSQL test service and distinct migration/integration step while preserving M3.1 gates and Python CI.
- `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `docs/{API_DESIGN,EXECUTION_MODEL,SECURITY,TESTING_STRATEGY,TECH_STACK,DECISIONS}.md`: setup, contracts, limits, and ADR.

## Tasks

1. [x] Write failing domain tests for each lifecycle matrix, terminal immutability, strict serde/status parsing, and explicit repeated-transition no-op; implement the core domain.
2. [x] Write failing migration/repository tests, then add SQLx, migrations, input/step validation, atomic creation, optimistic transitions, event sequence serialization, queries, and pagination.
3. [x] Add config tests for explicit stateless/PostgreSQL mode, redacted URL Debug, bounds, timeouts, migrations, and invalid settings; implement pool initialization and no-fallback startup.
4. [x] Add router tests for create/get/steps/events, malformed/unknown fields, UUID validation, payload bounds, 404/409/413/503 sanitization, loopback-only binding, and dependency-aware readiness.
5. [x] Run migration/repository integration tests against a disposable isolated PostgreSQL instance: idempotence, rollback, JSON, concurrent transitions, event order, connection/repository recreation, unavailable DB, and process restart.
6. [x] Add a PostgreSQL service to the Rust CI job and run explicit integration tests plus existing workspace gates; do not alter Python gates.
7. [x] Update docs/ADR and roadmap after real PostgreSQL tests; run Rust and Python checks, endpoint smoke tests, and `git diff --check`.

## Completion contract

- Every changed state and corresponding event are atomic; row locks/version checks prevent lost updates and duplicate sequences.
- Persistent mode fails startup on DB/migration failure; readiness degrades when required DB access is unavailable; liveness remains independent.
- No workflow/step is executed, scheduled, retried, or reset on restart.
- Database tests are not silently skipped. If no isolated PostgreSQL target is available, report the limitation and do not mark M3.2 complete.
- No user changes are overwritten, and no commit or push is made.
