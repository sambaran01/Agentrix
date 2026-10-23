# Execution model

## Distinct concepts
- **Run:** one scenario execution with isolated state and immutable run ID.
- **Step:** logical agent/workflow operation.
- **Invocation:** agent request to use a tool.
- **Attempt:** actual dispatch try; one invocation may produce multiple attempts.
- **Committed effect:** stateful mutation accepted by tool/provider; not inferred from HTTP success.
- **Response:** data/error observed by caller; may be missing despite commit.
- **Acknowledgment:** durable runtime accepts completion, distinct from provider commit.
- **Checkpoint:** persisted resumable workflow state (M3).

## M1 run lifecycle
The eventual scenario lifecycle is `CREATED → RUNNING → PASSED | FAILED | ERROR | TIMED_OUT`. `FAILED` means assertions fail; `ERROR` means runner/infrastructure error; `TIMED_OUT` means the run limit is reached. `PASSED` and `FAILED` require assertion evaluation and are not produced by M1.3.

M1.3 returns `INVOCATION_SUCCEEDED` when the registered agent returns a valid JSON object. This is an intermediate runner outcome, not a passed scenario: the scenario remains unresolved at `RUNNING` until M1.6 evaluates assertions, then maps to `PASSED` or `FAILED`. Agent exceptions, missing registrations, invalid contexts, and unsupported outputs return `ERROR`. No assertion results are fabricated.

M1.3 async timeouts use `asyncio.timeout` to request cooperative cancellation. Cancellation does not roll back or guarantee stopping external side effects; a coroutine that suppresses cancellation may finish after the deadline and is still classified `TIMED_OUT`, while one that never cooperates can keep the runner pending. Blocking code inside an async callable can prevent the event loop from delivering cancellation promptly. Synchronous agents run inline and cannot be forcibly stopped safely. If one completes after the deadline, the runner reports `TIMED_OUT` only after it returns, preserves a valid returned output, and notes that effects may already have occurred. The runner does not move sync work into an unmanaged thread or subprocess.

## Event envelope (proposed)
```json
{
  "schema_version": 1,
  "event_id": "uuid",
  "run_id": "uuid",
  "sequence": 7,
  "type": "tool.effect_committed",
  "timestamp": "2026-01-01T00:00:00Z",
  "step_id": "step-1",
  "invocation_id": "inv-1",
  "attempt_id": "attempt-1",
  "payload": {"tool": "refund_order", "effect_id": "effect-1"}
}
```
Sequence number is authoritative for ordering inside a run. Timestamps are not an ordering guarantee. Persist schema version and redacted payloads.

## Typical tool sequence
`tool.invoked → tool.attempt_started → [tool.effect_committed] → tool.response | tool.error`.
`timeout_after_commit` emits effect before timeout error. A second retry has a distinct attempt ID and potentially a distinct effect ID.

## M3 workflow lifecycle
States: `CREATED`, `QUEUED`, `RUNNING`, `WAITING`, `RETRYING`, `COMPLETED`, `FAILED`, `CANCELLED`.
- A Rust stable-toolchain service uses Tokio for bounded orchestration, Axum for HTTP APIs, SQLx for PostgreSQL transactions/migrations, and Serde/serde_json for versioned contracts.
- Creation transaction records workflow and initial event.
- Queue/lease claim uses PostgreSQL atomic transaction and fencing token.
- Rust coordinator dispatches to Python workers over versioned HTTP/JSON; workers report outcome with workflow/step/attempt/fencing identifiers.
- Coordinator transaction validates current lease and persists next state plus event.
- Expired lease may cause re-dispatch; duplicate delivery is expected and must be handled.
- Terminal states reject further transitions; cancellation of already committed external effects is not guaranteed.
- Bound asynchronous concurrency, shut down gracefully, and define cancellation-safe behavior around transactions and worker dispatch.

## Crash matrix
| Failure point | Observed risk | Required handling |
|---|---|---|
| Before dispatch | Task delayed | Lease recovery |
| During read-only tool | Duplicate read | Retry policy |
| After write commit, before reply | Ambiguous outcome | Idempotency key or reconciliation |
| After reply, before state persist | Duplicate attempt | Durable action record + provider idempotency |
| Coordinator restart | Stale claims | PostgreSQL state/lease fencing |
| Redis message duplicated (M6) | Double delivery | Claim validation, not queue trust |

No universal exactly-once claim.
