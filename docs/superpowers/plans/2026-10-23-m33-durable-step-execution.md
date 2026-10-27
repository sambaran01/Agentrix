# M3.3 Durable Step Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Execute sequential, code-registered Rust steps from PostgreSQL with fenced leases, heartbeats, cancellation, and restart recovery.

**Architecture:** Add a versioned migration for stable step order, handler IDs, durable attempts, leases, and fencing. The repository owns transactional claim/heartbeat/result/failure/cancellation operations; a bounded Tokio worker pool polls PostgreSQL and invokes only an immutable in-process handler registry. HTTP execution is opt-in and requires persistent PostgreSQL mode.

**Tech Stack:** Existing Rust workspace, Tokio, Axum, SQLx/PostgreSQL, Serde/serde_json, tracing, thiserror.

**Spec:** User-provided Agentrix M3.3 specification; contracts in `docs/EXECUTION_MODEL.md` and `docs/API_DESIGN.md`.

## Global Constraints

- PostgreSQL is the authoritative work queue and durable state.
- Workflows are sequential; a handler receives only its own persisted JSON input.
- Handler execution is at-least-once across lease expiry; no exactly-once external effects are claimed.
- A result commit requires the current worker, attempt, unexpired lease, and fencing token.
- Execution is explicitly enabled and requires PostgreSQL; no in-memory fallback.
- HTTP remains loopback-only and handlers are trusted compiled Rust code.
- Preserve M1–M3.2 and do not implement retries beyond expired-lease reclamation.

## Review Focus

- Migration of pre-existing `RUNNING` steps with no lease: treat them as immediately reclaimable, never as completed.
- Two workers claiming concurrently: one workflow lock and `SKIP LOCKED` must produce a single valid lease.
- Lease expiration during handler work: a later claim fences the old worker; old output cannot commit.
- Cancellation racing result commit: serialize on the workflow row; whichever transaction wins determines durable state, and cancelled work cannot commit afterward.
- Handler panic, timeout, invalid output, or database loss: persist only safe error codes when ownership remains valid; otherwise leave lease recovery to PostgreSQL time.

---

### Task 1: Domain and schema

**Files:** `crates/agentrix-coordinator/migrations/0002_durable_execution.sql`, core workflow types, persistence models, migration tests.

- [x] Add tests for stable step ordering, handler IDs, attempt status, lease constraints, migration upgrade from M3.2, and safe old `RUNNING` rows.
- [x] Add migration and typed attempt/claim models; keep the M3.2 workflow/step status set unchanged.
- [x] Run focused PostgreSQL migration tests.

### Task 2: Transactional lease repository

**Files:** `crates/agentrix-coordinator/src/persistence/repository.rs`, `errors.rs`, `models.rs`, integration tests.

- [x] Test atomic sequential claims, heartbeat owner/token checks, expired-lease reclaim, monotonic fencing, stale commits, output persistence, failure propagation, cancellation, and event order.
- [x] Implement parent-row serialization, database-time lease checks, attempt history, event append, and workflow terminal updates in transactions.
- [x] Run focused PostgreSQL repository tests, including concurrent claim and cancellation/result races.

### Task 3: Handler registry and worker pool

**Files:** `src/execution/handlers.rs`, `src/execution/worker.rs`, `src/execution/mod.rs`, Rust unit/integration tests.

- [x] Test explicit duplicate-safe registration, typed JSON input/output, missing handlers, invalid data, panics, cooperative timeout, lease loss, bounded workers, and stop-claiming shutdown.
- [x] Implement the in-process handler registry and bounded Tokio poll/execute/heartbeat loop; never load code from PostgreSQL.
- [x] Run focused unit and database-backed worker tests.

### Task 4: Configuration, API, and lifecycle

**Files:** `src/config.rs`, `src/app.rs`, `src/health.rs`, `src/main.rs`, lifecycle tests.

- [x] Test execution-mode validation, loopback API submission, registered-handler validation, cancellation, status/attempt reads, worker readiness, and stateless/metadata-mode compatibility.
- [x] Wire explicit execution mode to PostgreSQL, handler registry, worker pool, bounded shutdown, and strict request validation.
- [x] Run router and coordinator process tests.

### Task 5: Documentation, CI, and acceptance

**Files:** `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `docs/EXECUTION_MODEL.md`, `docs/API_DESIGN.md`, `docs/SECURITY.md`, `docs/TESTING_STRATEGY.md`, `docs/DECISIONS.md`, `.github/workflows/ci.yml`.

- [x] Add ordered multi-step success, crash/reclaim, stale-worker, restart, cancellation, active-shutdown, database-reconnect, and concurrency acceptance tests against disposable PostgreSQL.
- [x] Document at-least-once behavior, sequential limitations, handler trust, shutdown, and external-effect ambiguity.
- [x] Run all available Rust and Python checks and `git diff --check`; real PostgreSQL recovery tests pass. Hosted CI remains pending.
