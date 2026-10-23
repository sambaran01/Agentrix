# PostgreSQL durable workflow state (M3.2–M3.3)

## Source-of-truth model
PostgreSQL is the authoritative store for Rust coordinator workflow state.
SQLx applies embedded versioned migrations. M3.2 persists workflow metadata,
steps, and append-only events; M3.3 adds sequential execution metadata and
attempt history. M3.3 runs registered Rust handlers in-process. A future Python
worker protocol must report outcomes to the Rust coordinator and must not write
scheduling truth directly. Redis Streams, when added in M6, is not a persistence
layer.

Current tables are `workflow_runs`, `workflow_steps`, `workflow_events`, and
`workflow_step_attempts`. Workflow rows persist name, status, JSON input/output,
safe error code, timestamps, and version. Step rows persist parent run, declared
ordinal, name, registered handler ID, status, JSON input/output, safe error
code, timestamps/version, lease owner/expiration, heartbeat, fencing token, and
current attempt ID. Attempt rows preserve worker, attempt number, fencing token,
status, lease/heartbeat timestamps, completion time, and safe error code. Event
rows use a per-workflow unique sequence, optional step ID, transition/event type,
status values, timestamp, and JSON metadata. SQL migration names and checks are
in `crates/agentrix-coordinator/migrations/`.

Action records, checkpoints, approvals, tenant isolation, and an outbox are not
implemented by M3.3 and remain future design work.

## Constraints and transactions
- Unique `(workflow_run_id, sequence)` enforces per-run event ordering.
- Unique step ordinal, name, attempt number, and fencing token constraints prevent ambiguous order/attempt identities.
- Workflow row locks serialize per-workflow state changes and event allocation; claims use `FOR UPDATE SKIP LOCKED` and database time.
- Lease ownership, current attempt, unexpired lease, and fencing token are checked inside heartbeat/result transactions.
- State/result/attempt changes and matching event writes commit or roll back together.
- Redis cannot replace PostgreSQL as durable state or authorize a claim.

## Crash-after-commit ambiguity
A database lease or result record does not atomically commit a third-party side effect. M3.3 may execute a handler again after lease expiry, including after an external effect succeeded but before result persistence. Fencing protects PostgreSQL state only; external operations need their own idempotency or reconciliation contract. M3.3 does not provide external-effect reconciliation or exactly-once guarantees.

## Operations
Versioned migrations, indexes on active workflow status and lease expiry, backup/restore tests, retention/redaction policy, bounded payloads, and performance plans. Define RLS/tenant isolation before multi-user deployment.

## M1 separation
Local test reports use `.agentrix/runs/` JSON. Do not introduce PostgreSQL into M1 for architectural symmetry.
