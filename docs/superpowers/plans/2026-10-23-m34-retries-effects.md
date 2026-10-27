# M3.4 Durable Retry and External-Effect Safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add bounded PostgreSQL-backed retry scheduling, stable per-step operation identity, and explicit external-effect reconciliation without claiming exactly-once execution.

**Architecture:** Persist validated retry policies, retry eligibility, attempt outcome/retry decisions, stable operation identity, and effect evidence in PostgreSQL. Keep claims, lease fencing, event append, and ledger transitions transactional. Extend handlers through an execution context and explicit retry-safety/reconciliation registration while retaining the legacy registration API conservatively.

**Tech Stack:** Existing Rust workspace, Tokio, Axum, SQLx/PostgreSQL, Serde/serde_json, UUID, thiserror.

**Spec:** User-provided Agentrix M3.4 task; implementation contracts in `docs/EXECUTION_MODEL.md`, `docs/API_DESIGN.md`, and `docs/SECURITY.md`.

## Global Constraints

- PostgreSQL remains the authoritative source of workflows, retry schedules, attempts, fences, and external-operation evidence.
- Retry decisions are bounded, persisted, and evented; no in-memory retry queue is authoritative.
- `max_attempts` counts every execution claim, including handler failures and lease-expiry recovery; recovery does not reset the budget.
- Existing handler failures remain terminal unless a configured policy explicitly retries a typed category.
- An unresolved declared external operation is ambiguous, not a confirmed no-effect result.
- Only handlers explicitly declared pure/repeatable or provider-idempotent may automatically repeat ambiguous execution; provider idempotency is a handler/provider contract, not a guarantee made by Agentrix.
- A reconciliation callback may inspect/resolve an operation but must not execute its external action again.
- Keep loopback-only HTTP, bounded payloads, safe error codes, old migrations/data, and M1–M3.3 APIs/behavior where not superseded by explicit M3.4 safety semantics.
- No Python worker protocol, Redis, DAG scheduler, dashboard, or M3.5/M3.6 work.

## Review Focus

- A lease expires after a side effect but before result commit: preserve UNKNOWN and block unsafe replay.
- A handler returns a known no-effect failure: retry only when its typed category is allowed and policy budget remains.
- A retry becomes due while the coordinator is down: do not claim it before persisted `next_eligible_at`.
- A stale owner tries to update operation evidence or schedule a retry: reject it inside the transaction.
- Cancellation races a retry or operator resolution: serialize on the workflow row and prevent new work after cancellation.

---

### Task 1: Retry and operation domain contracts

**Files:** `crates/agentrix-core/src/workflow.rs`, `crates/agentrix-coordinator/src/persistence/models.rs`, new `crates/agentrix-coordinator/src/retry.rs`, unit tests.

- [ ] Add typed retry policy, error category, attempt outcome/retry decision, operation status, and reconciliation outcome models with strict validation and deterministic bounded backoff.
- [ ] Define additive migration `0003_retry_and_effects.sql` for policy, due time, operation identity, attempt metadata, and effect ledger constraints/indexes.
- [ ] Test policy bounds, category parsing, deterministic backoff/jitter, stable operation identity, and legacy/default values.
- [ ] Run Rust formatting and focused unit tests.

### Task 2: Transactional repository behavior

**Files:** `crates/agentrix-coordinator/src/persistence/{repository.rs,models.rs,errors.rs}`, migration tests, PostgreSQL integration tests.

- [ ] Add transactional schedule-retry, claim-due-work, block-ambiguous, declare-operation, record-outcome, reconcile, and manual-resolution methods.
- [ ] Ensure all state, attempt, operation-ledger, and event updates validate active owner/attempt/fence and commit atomically.
- [ ] Test retry exhaustion, due-time ordering, restarts during backoff, concurrent due claims, cancellation races, outcome transitions, stale evidence writes, and rollback.
- [ ] Run focused real PostgreSQL repository tests.

### Task 3: Handler context and worker policy

**Files:** `crates/agentrix-coordinator/src/execution/{handlers.rs,worker.rs,mod.rs}`, handler and execution integration tests.

- [ ] Extend registration with explicit retry-safety and optional reconciliation callbacks; preserve legacy registration with conservative defaults.
- [ ] Expose workflow/step/attempt/fence/operation identity and cancellation through a typed execution context without SQLx types.
- [ ] Integrate retry waits, safe retry decisions, timeout/crash ambiguity, reconciliation-only behavior, and bounded worker polling.
- [ ] Test transient retry success, retry exhaustion, no retry for unclassified ambiguity, idempotent retry using a stable key, and handler non-reexecution after confirmed applied evidence.
- [ ] Run handler and PostgreSQL worker tests.

### Task 4: HTTP query and resolution surface

**Files:** `crates/agentrix-coordinator/src/app.rs`, `errors.rs`, API tests.

- [ ] Expose retry/attempt/operation evidence with stable bounded read responses.
- [ ] Add a loopback-only resolution endpoint requiring expected workflow version and structured evidence; allow only explicit confirmed outcomes and never mutate historical events.
- [ ] Test invalid, stale, oversized, and conflicting resolutions and safe response/error data.
- [ ] Run HTTP contract tests.

### Task 5: End-to-end demonstrations, docs, and CI

**Files:** `.github/workflows/ci.yml`, `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `docs/{EXECUTION_MODEL.md,API_DESIGN.md,SECURITY.md,TESTING_STRATEGY.md,DECISIONS.md}`.

- [ ] Add PostgreSQL demonstrations for pure transient retries, exhaustion, stable operation identity, timeout-after-effect ambiguity, safe reconciliation/idempotency, stale fencing, restart during backoff, and manual resolution.
- [ ] Document attempt accounting, failure categories, compatibility/default behavior, policy limits, unknown outcomes, provider idempotency assumptions, and manual resolution.
- [ ] Run locked Rust checks, real PostgreSQL tests, Python regression checks, and `git diff --check`; mark M3.4 complete only after real database acceptance passes.
- [ ] Keep M3.5 and M3.6 not started.
