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

## M2.1 recording lifecycle
Recording is opt-in and observes only invocations made through the run's
registered-tool boundary. A per-run capture assigns each interaction sequence at
the same synchronous boundary where `tool.invoked` is appended, before any async
lock wait; this preserves observed invocation order for concurrent callers.
Terminal outcomes include read-only and mutating responses, idempotent replay,
fault-injected timeout/service errors, handler errors, limit errors, and
cancellation. The interaction's `effect_ids` are selected from committed ledger
records by invocation ID, so a timeout-after-commit retains only real commits and
an idempotent replay adds no effect evidence.

`COMPLETE` means all calls begun through this managed boundary have a terminal
record and capture limits omitted none. A tool still active when the session is
sealed is marked unfinished and makes the recording `INCOMPLETE`; capture or
artifact-write failure is `FAILED`. Assertion failure, agent failure, or timeout
does not alone make a recording incomplete when all observed calls terminated.
Completeness is not scenario success and does not imply all external agent work
was observed or that redacted payloads can be replayed. Request/response payload
availability is represented separately.

New schema-v1 recordings also include canonical agent input and the
`canonicalization_version`; both additions are optional for reading older
recordings. Input uses the same sensitive-field redaction and payload limits as
other captured JSON. Missing or unavailable input is readable but cannot replay.

## M2.2 replay lifecycle
Replay first validates the recording, requires `COMPLETE` capture, supported
canonicalization, and available exact inputs/requests/keys/successful responses.
It then resolves the recorded agent identifier and invokes it with a replay-only
`ToolAccess`. A single lock-protected cursor consumes the contiguous recorded
sequence; tool name, canonical arguments, and idempotency key must match before
the recorded response/error is returned. A mismatch permanently poisons the
cursor, and a successful agent return with unused expected calls is divergence.
Concurrent calls are ordered by managed-boundary arrival; execution scheduler
order is not promised deterministic.

`ReplayResult` distinguishes `REPLAYED`, `DIVERGED`, and `AGENT_ERROR`. Replayed
timeout/service/handler errors are raised in typed tool-error classes so agents
can handle them as in normal runs. The replay boundary does not invoke registered
handlers, make new effects, mutate a simulation state, or restore historical
effects. Historical effect IDs are reported separately; final state and scenario
assertions cannot be reconstructed from M2.1 recordings. Replay does not apply
the source timeout limit, and cancellation of async agent code is cooperative;
synchronous agents that block the event loop cannot be stopped safely.

## Typical tool sequence
`tool.invoked → tool.attempt_started → [tool.effect_committed] → tool.response | tool.error`.
Before-execution timeouts and simulated service errors terminate at `tool.error` without invoking the handler. `timeout_after_commit` emits any actual effect before timeout error and no success response. A retry has a distinct attempt ID and may create a second effect unless the simulated provider recognizes the same idempotency key.

`max_tool_calls` counts invocations at the registered tool boundary, not handler attempts. Every request through that boundary consumes budget, including failures, injected faults, and idempotent replays. An over-limit request gets an invocation plus a limit error and no attempt; direct external calls are unobserved and outside this limit.

## M2.4 LangGraph execution
`LangGraphAgent` adapts a compiled graph's public asynchronous `ainvoke` to the
existing Agentrix callable protocol. Each run receives a deep-copied initial
state merged with the scenario-derived mapped input and a deep-copied config;
Agentrix does not reuse graph state between runs. Input/output mappers are
explicit and do not assume a `messages` key. LangGraph nodes can access
`ExecutionContext` through the public graph `context`/`Runtime` interface or use
`make_agentrix_tools()` with a `ToolNode`; wrappers resolve context from the
current invocation, not a process-global variable.

The adapter propagates graph exceptions and cancellation. Existing runner
timeouts still use cooperative async cancellation and do not undo effects that
already committed. Non-null external checkpointers are rejected; Agentrix cannot
isolate, reset, or audit a user's external checkpoint store. Graph-internal
transitions are not recorded. The existing interaction recorder, sequential
strict replay cursor, and regression engine observe only managed-tool calls.

## M2.5 model and retrieval calls
`ExecutionContext.models.generate(provider_name, request)` and
`ExecutionContext.retrievers.search(retriever_name, request)` are separate
managed boundaries in the same per-run session as simulated tools. Calls receive
their own boundary identifier and operation (`model/generate` or
`retriever/search`), consume the matching per-run call budget, and use the same
run-local deterministic fault schedule. Model inference and retrieved documents
are observations, not committed business effects. Retrieval IDs exposed to the
citation assertion are the actual document IDs returned through the managed
retriever.

The managed service session serializes provider/retriever dispatch within a run
after assigning the capture sequence at boundary entry. For concurrent calls,
that observed entry order is the recording order; no deterministic cross-run or
task-scheduler order is guaranteed. Cancellation propagates through the async
boundary. Provider errors are converted to safe typed errors; cancellation is
not interpreted as a valid model response. Request, response, and retrieval
payloads have strict 256 KiB bounds. `max_model_calls` and
`max_retrieval_calls` count managed requests, including injected faults and
rejected over-limit requests; direct agent calls bypassing these APIs are not
covered. The `partial_results` fixture fault returns the first floor-half of
the configured documents (zero documents when the fixture has only one), and
is recorded as a distinct injected observation from `empty_results`.

## Later M3 Python worker target
The following cross-language dispatch model is a later M3 target, not part of
M3.3. M3.3 currently runs registered Rust handlers in the coordinator process;
the persisted M3.3 lifecycle and lease behavior are specified above.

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

M3.1 provides the Rust workspace and stateless Axum service. M3.2 adds an
explicit PostgreSQL persistence mode using SQLx and embedded versioned
migrations. Stateless mode remains the default. Persistent startup fails if
database connection or requested migration behavior fails; it never silently
falls back to memory. Readiness checks PostgreSQL only in persistent mode,
while liveness stays independent.

### M3.2 persisted lifecycle

Workflow and step statuses use the lifecycle `PENDING → RUNNING →
COMPLETED|FAILED|CANCELLED`, with `PENDING → CANCELLED` also allowed. The
transition matrix is enforced centrally in `agentrix-core`; terminal states
cannot transition. Same-state requests are no-ops only when their expected
version matches the current version. A stale expected version conflicts.

Creating a workflow atomically writes the workflow, initial steps, and
`workflow.created`/`step.created` events. The workflow creation event receives
sequence 1; step creation events follow the input step order. Every state
transition locks the workflow row, validates current status and expected
version, updates state/version, then appends an event in the same transaction.
Step transitions lock the parent workflow before the step row, serializing all
per-workflow event sequence allocation. A step may transition only while its
parent workflow is RUNNING; workflow changes do not cascade to child steps.
Any failure rolls the transaction back.
Event sequences are authoritative ordering; PostgreSQL timestamps are
`TIMESTAMPTZ` values using the database clock.

PostgreSQL is the source of truth. Restart does not reset or fail nonterminal
runs and does not execute/reschedule any work. M3.2 only creates and queries
workflow metadata, steps, and events; it does not schedule, execute, lease,
retry, or communicate with Python workers. Python continues to own agents and
local test/simulation behavior.

### M3.3 sequential execution and recovery

M3.3 adds an explicitly enabled in-process Rust worker pool over PostgreSQL.
Each executable step has a persisted ordinal and a code-registered handler ID.
Only the first non-completed step in a workflow is eligible; no later step
receives implicit workflow state or earlier outputs. A handler receives only
its own persisted JSON input and returns bounded JSON output. Empty workflows
are rejected by executable submission; metadata-only mode continues to allow
empty workflows and does not schedule them.

A claim transaction locks one eligible workflow with `SKIP LOCKED`, then the
step row, creates a durable attempt, assigns a worker and database-time lease,
increments the step's fencing token, and writes events. The workflow and step
become `RUNNING` on the first claim. At most one live lease can exist per
workflow. Workers poll PostgreSQL; no in-memory queue is authoritative.

Heartbeats extend a lease only when step, worker, attempt, fencing token, and
unexpired database-time lease still match. A result transaction checks those
same values and lease validity under the workflow/step locks before persisting
the output and completion event. The final completed step completes the
workflow in that transaction. A stale or expired worker cannot commit.

An expired `RUNNING` step remains `RUNNING`: recovery marks its prior attempt
`ABANDONED`, appends a reclaim event, and starts a new attempt with a larger
fencing token and lease. This is at-least-once handler execution. A process or
database failure after an external side effect but before result commit can
cause that side effect to repeat; fencing protects Agentrix state, not external
systems. No exactly-once external-effect guarantee is made.

Handler errors, panics, invalid/oversized outputs, and cooperative handler
timeouts fail the step and workflow under the initial policy; unstarted later
steps are cancelled. Only lease expiry is automatically reclaimed. Workflow
cancellation prevents new claims, cancels pending steps, invalidates a running
step's lease/token, and makes its eventual result commit fail. Cancellation
cannot undo external effects already made. On shutdown workers stop claiming
and drain active handlers only until the configured deadline; work not committed
by then remains leased until expiry. Coordinator restart resumes pending or
expired work without resetting completed steps.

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
