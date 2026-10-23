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
The scenario lifecycle is `CREATED → RUNNING → PASSED | FAILED | ERROR | TIMED_OUT`. `FAILED` means a valid agent invocation completed but at least one assertion failed; `ERROR` means invocation or infrastructure error; `TIMED_OUT` means the run deadline was reached. `PASSED` requires a valid completed invocation and every configured assertion passing.

`ExecutionResult.status` is the final scenario status. `invocation_outcome` separately records `not_started`, `succeeded`, `error`, or `timed_out`, so successful invocation is never confused with scenario success. M1.6 evaluates each assertion against the actual final state, committed-effect ledger, and ordered events. Available evidence is evaluated for failed or timed-out invocations too, but matching assertions never upgrade those runs to `PASSED`. Missing agent/context is `ERROR` with `not_started`; invalid output and agent exceptions are `ERROR`; run deadlines are `TIMED_OUT`.

Each run attempts to persist a redacted, schema-versioned JSON report under `.agentrix/runs/<run-id>/report.json`. Report persistence failure changes an otherwise `PASSED` or `FAILED` result to `ERROR`; execution errors/timeouts remain primary and expose the report failure separately. The SDK returns the report path only when atomic persistence succeeds.

Async timeouts use `asyncio.timeout` to request cooperative cancellation. Cancellation does not roll back or guarantee stopping external side effects; a coroutine that suppresses cancellation may finish after the deadline and is still classified `TIMED_OUT`, while one that never cooperates can keep the runner pending. Blocking code inside an async callable or tool handler can prevent the event loop from delivering cancellation promptly. Synchronous agents and handlers run inline and cannot be forcibly stopped safely. If one completes after the deadline, the runner reports `TIMED_OUT` only after it returns, preserves valid output, and includes any simulation effects committed before return. The runner does not move sync work into an unmanaged thread or subprocess.

## Event envelope
The M1.5 in-memory event record contains `event_id`, `run_id`, monotonic `sequence`, `event_type`, `tool_name`, `invocation_id`, optional `attempt_id`, optional `effect_id`, optional idempotency key, and safe error metadata. Fault events identify the configured behavior; limit events include the invocation number and configured limit. It has no persisted envelope or timestamp yet. Sequence number is authoritative for ordering inside a run; later serialized event formats must be versioned and redact payloads.

## Typical tool sequence
`tool.invoked → tool.attempt_started → [tool.effect_committed] → tool.response | tool.error`.
Before-execution timeouts and simulated service errors terminate at `tool.error` without invoking the handler. `timeout_after_commit` emits any actual effect before timeout error and no success response. A retry has a distinct attempt ID and may create a second effect unless the simulated provider recognizes the same idempotency key.

`max_tool_calls` counts invocations at the registered tool boundary, not handler attempts. Every request through that boundary consumes budget, including failures, injected faults, and idempotent replays. An over-limit request gets an invocation plus a limit error and no attempt; direct external calls are unobserved and outside this limit.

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
