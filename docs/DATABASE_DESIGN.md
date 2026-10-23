# PostgreSQL design — planned M3, not needed in M1

## Source-of-truth model
M3 durable workflow persistence will be implemented in Rust using SQLx and versioned SQLx migrations. PostgreSQL remains authoritative; Python workers report outcomes to the Rust coordinator and do not write scheduling truth directly. Redis Streams, when added in M6, is not a persistence layer.

Suggested relational entities:
- `workflows(id, definition_version, status, created_at, updated_at, version)`
- `steps(id, workflow_id, logical_key, status, attempt_count, ...)`
- `attempts(id, step_id, lease_token, worker_id, deadline, status, ...)`
- `events(id, workflow_id, sequence, type, payload_redacted, created_at)`
- `action_records(id, workflow_id, step_id, idempotency_key, provider_ref, status, ...)`
- `checkpoints(id, workflow_id, step_id, schema_version, payload, ...)`
- `approvals(id, workflow_id, action_id, status, expires_at, actor, ...)` (M4)

Names and columns are **design candidates**, not committed migrations. Do not add Rust dependencies or migrations until M3 implementation begins.

## Constraints and transactions
- Unique `(workflow_id, sequence)` for event ordering.
- Unique idempotency key scoped to provider/action where supported.
- Optimistic `version` or row locks for legal workflow transitions.
- Lease claims atomic in PostgreSQL; fencing token checked on completion.
- Persist state transition and event in the same transaction.
- Outbox table for external delivery notifications if required; Redis cannot replace durable commit.

## Crash-after-commit ambiguity
A database action record does not magically atomically commit a third-party payment. Persist intent before dispatch, pass provider idempotency key, and reconcile provider outcome after uncertainty. If provider lacks idempotency/query capability, surface `UNKNOWN` and require human/manual resolution rather than unsafe automatic retry.

## Operations
Versioned migrations, indexes on active workflow status and lease expiry, backup/restore tests, retention/redaction policy, bounded payloads, and performance plans. Define RLS/tenant isolation before multi-user deployment.

## M1 separation
Local test reports use `.agentrix/runs/` JSON. Do not introduce PostgreSQL into M1 for architectural symmetry.
