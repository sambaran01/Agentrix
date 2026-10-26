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

## Python durable client and worker control
M3.5's Python durable client submits JSON workflow definitions with Rust
handler identifiers and reads state from the Rust HTTP API. It does not execute
Python callables in Rust. M3.3 currently runs registered Rust handlers in the
coordinator process; the persisted lifecycle and lease behavior are specified
above.

## M3 workflow lifecycle
States: `CREATED`, `QUEUED`, `RUNNING`, `WAITING`, `RETRYING`, `COMPLETED`, `FAILED`, `CANCELLED`.
- A Rust stable-toolchain service uses Tokio for bounded orchestration, Axum for HTTP APIs, SQLx for PostgreSQL transactions/migrations, and Serde/serde_json for versioned contracts.
- Creation transaction records workflow and initial event.
- Queue/lease claim uses PostgreSQL atomic transaction and fencing token.
- Rust coordinator executes registered Rust handlers in its bounded in-process worker pool and commits outcomes with workflow/step/attempt/fencing identifiers.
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

Under the original M3.3 policy, an expired `RUNNING` step remained `RUNNING`:
recovery marked its prior attempt `ABANDONED`, appended a reclaim event, and
started a new attempt with a larger fencing token and lease. M3.4 refines this
behavior according to the persisted safety policy below. Handler or database
failure after an external side effect can still make its outcome ambiguous;
fencing protects Agentrix state, not external systems. No exactly-once
external-effect guarantee is made.

Under M3.3's initial policy, handler errors, panics, invalid/oversized outputs,
and cooperative timeouts failed the step/workflow and cancelled unstarted later
steps. M3.4 applies the persisted retry policy and effect-safety rules in the
following section. Workflow cancellation prevents new claims, cancels pending
steps and retry waits, invalidates a running step's lease/token, and makes its
eventual result commit fail. Cancellation cannot undo external effects already
made. On shutdown workers stop claiming and drain active handlers only until the
configured deadline; work not committed by then remains leased until expiry.
Coordinator restart resumes pending or expired work without resetting
completed steps.

### M3.4 retry policy and external-effect safety

Each step persists a strict retry policy. `max_attempts` is 1–10 and counts
every durable claim, including a claim reclaimed after lease expiry. A lease
recovery is not a handler-reported failure, but it consumes a claim because the
engine cannot know whether the old process or an external request stopped.
When the handler-invocation marker was not written, the abandoned attempt is
classified `NOT_INVOKED`; a marked attempt may have reached user code and is
treated conservatively as potentially effectful.

The policy bounds `initial_delay_ms` to 50–300000, `max_delay_ms` from the
initial delay through 300000, the backoff multiplier to 1–10, and jitter to
0–50%. Defaults are 3 claims, 1000 ms initial delay, 60000 ms maximum delay,
2x backoff, zero jitter, and no retryable error categories. Backoff is
calculated deterministically from step ID and attempt number; PostgreSQL's
clock determines `next_eligible_at`. The scheduler only selects due `RETRY_WAIT`
steps, avoiding an in-memory retry queue. A configured category and a safe
outcome are both required to schedule a known-failure retry.
`HandlerError::new` treats generic handler and output failures as `AMBIGUOUS`;
only pre-handler validation/lookup errors are known no-effect by default. A
handler may use `HandlerError::classified` to assert a known no-effect outcome,
but that assertion is trusted and should only be used when supported by evidence.

The default handler safety is `NON_REPEATABLE`. `register()` uses that same
conservative default; `register_with_safety()` makes a handler's declared
contract explicit. The stored step policy and registered handler safety must
match. `PURE` handlers may be repeated; `PROVIDER_IDEMPOTENT` handlers may
repeat only when the provider honors the stable operation key; `RECONCILIABLE`
handlers supply a query-only reconciler; `NON_REPEATABLE` handlers with an
ambiguous result move the workflow to `NEEDS_ATTENTION`. These declarations
are trusted-handler contracts, not verified properties.

### External operation protocol

Each step has a stable UUID operation identity persisted before its first
claim. It is scoped to one workflow step and does not change across retries or
fencing generations. Every claim instead receives a distinct attempt ID and a
monotonically increasing fencing token. Handlers obtain these values through
`ExecutionContext`; the operation key is not emitted in HTTP, logs, serialized
records, or event metadata.

An effectful handler calls `declare_external_operation()` before sending the
provider request. It then calls `record_external_outcome()` with
`CONFIRMED_APPLIED` and a result, `CONFIRMED_NOT_APPLIED`, or `UNKNOWN` plus
structured evidence. Ledger updates and their events are transactional and
validate the current lease/fence. A confirmed applied result is completed from
that persisted evidence without repeating the provider call. A reconciler may
query external state and return one of those outcomes; it must not perform the
original action. `UNKNOWN` remains durable and blocks unsafe attempts.

On handler timeout/error, a `RECONCILIABLE` handler is queried immediately.
`CONFIRMED_APPLIED` completes from evidence; `CONFIRMED_NOT_APPLIED` can use
the configured retry policy; `UNKNOWN`, missing reconciliation support, or
reconciliation persistence failure blocks for attention. A provider-idempotent
handler may retry with the same operation key only when its configured error
category permits it. A non-repeatable ambiguous result is never auto-retried.
Lease recovery after a started handler follows the same safety split: unsafe
operations need attention, reconciliable operations are queried on the next
claim, and repeatable/idempotent operations may reclaim within the attempt
budget. Lease expiry alone is not proof that the old handler stopped or that an
external effect rolled back.
While PostgreSQL is unavailable, the coordinator cannot durably record that
outage. A later claim records the observable lease expiry and classifies a
started handler conservatively; `LEASE_EXPIRED` does not prove the coordinator
process itself crashed.

`RUNNING → RETRY_WAIT → RUNNING` is persisted with attempt metadata, due time,
and events. Exhausted known-safe retries end in `FAILED`; an exhausted or
ambiguous effect with unknown provider state ends in `NEEDS_ATTENTION`. A
version-checked local resolution can mark an unknown operation applied or not
applied, with structured evidence. Confirming not-applied resumes only if
attempt budget remains. Cancellation cancels due retries and prevents claims.
Manual resolution is unauthenticated and safe only on the loopback local API.
Cancellation remains terminal: an attempt cancelled before the invocation marker
is recorded as `NOT_INVOKED`; a marked attempt records `CANCELLED`. If an
effectful handler had started without confirmed provider evidence, cancellation
also records the external operation as `UNKNOWN`. Cancellation prevents another
attempt but does not roll back an external action. The minimal resolution route
does not resume cancelled workflows.

The migration is additive: existing M3.3 rows receive bounded policy defaults
with `NON_REPEATABLE` safety, preserving IDs and history while preferring
manual attention over an unverified repeat. This remains at-least-once handler
execution for explicitly repeatable operations. Agentrix does not guarantee
exactly-once effects, provider idempotency, provider visibility, or correctness
of handler/reconciler declarations.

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

The M6 worker records Redis hint consumption separately from the authenticated
claim it schedules. This is test observability only: Redis content still cannot
assign a task, and the coordinator validates claim ownership and fencing in
PostgreSQL.

## M3.5 Python durable client boundary

The optional `agentrix[durable]` client submits JSON workflow definitions to
the Rust coordinator's `/v1` API and reads its authoritative workflow, step,
result, event, attempt, and external-operation state. The client performs no
local execution and maintains no second workflow state machine. A submitted
step contains a Rust `handler_id`; Python callables, entry-point plugins, and
M1/M2 scenarios are not serialized or dispatched. The current coordinator
binary registers `json.identity`.

The client uses pooled HTTPX requests with bounded timeouts, payloads, and page
sizes. Only the explicit wait helper polls. Mutation requests are never
automatically retried. A lost create response is `AmbiguousWorkflowSubmission`,
because the Rust transaction may have committed; request idempotency is not
implemented. This is separate from the stable M3.4 step operation key. Client
timeouts do not alter or infer workflow status. The results route returns
ordered outputs with an explicit `has_output` bit, preserving JSON null versus
no persisted result. `NEEDS_ATTENTION` remains distinct from terminal success;
version-checked resolution requires operator-supplied evidence.

## M3.6 audit findings and evidence
The generic metadata transition API is narrower than the worker state machine:
it cannot cancel a workflow, move a resource into or out of `NEEDS_ATTENTION`,
or directly complete/fail a workflow or step. Those operations use dedicated
transactional worker, cancellation, or version-checked resolution paths.
Workflow completion checks that every step is complete; step transitions lock
the parent workflow before the step, preserving event sequencing and
coordinating cancellation with result commits.

Local process-kill tests terminate the coordinator after workflow creation
commits but before its HTTP response, during handler execution, and after a
confirmed external-operation ledger write but before result persistence. The
create is queryable after restart despite no acknowledgment; handler execution
is recovered after lease expiry with a new fencing generation and attempt; the
confirmed operation completes from evidence without being repeated. Other
transaction, retry, cancellation, heartbeat, reconciliation, and stale-fence
boundaries are exercised by real PostgreSQL integration tests, but not every
instruction is individually process-killed. See
`docs/M3_RELEASE_READINESS.md` for the evidence matrix and limits.

## M4.1 worker registration control plane

M4.1 adds an independent Rust worker process and a versioned HTTP/JSON control
protocol, `worker-protocol/v1`. The worker starts with a logical UUID worker
ID, creates a fresh per-process instance UUID, authenticates with the configured
shared bearer token, registers its runtime/capability metadata, and sends
monotonic heartbeats. It does not claim work, execute handlers, connect to
PostgreSQL, or alter workflow scheduling. M3.3's in-process execution loop is
unchanged.

PostgreSQL stores the current registration, SHA-256 authentication fingerprint,
registration generation, latest heartbeat sequence/request/response, database-
time lease, sanitized metadata, and lifecycle event sequence. Registration is
serialized per logical worker identity in a transaction. Exact re-registration
by the same live process is idempotently acknowledged; same-instance changed
payload and competing live instances conflict. A stopped or expired registration
may be replaced only with a higher generation. The generation prevents an old
instance from heartbeating after replacement.

Heartbeat update, sequence/status validation, lease renewal, cached response,
and any lifecycle event commit atomically. Exact retry of the latest heartbeat
returns its saved response as a duplicate but does not extend lease again.
Older, skipped, conflicting, expired, or stale-generation updates are rejected.
Database time defines lease expiry. A bounded coordinator scanner marks due
registrations `EXPIRED` and appends lifecycle evidence; query `available` is
also computed against DB time so a delayed scan cannot keep an expired worker
available. The lifecycle (`REGISTERED`, `ACTIVE`, `DRAINING`, `EXPIRED`,
`STOPPED`) describes registration liveness only; expiry does not prove process
death and does not modify workflow-step execution leases.

Workers retry transient transport and live-registration conflicts with
cancellation-aware exponential delay and bounded jitter. Authentication and
protocol/schema errors are permanent. Ambiguous registration retry uses the
same instance ID and exact registration body. On graceful shutdown the worker
sends a bounded final `STOPPED` heartbeat; if the coordinator cannot confirm,
the worker exits without claiming durable stop and the lease eventually expires.
Remote worker URLs require HTTPS; coordinator binding remains loopback-only.
Capabilities are advertised metadata only, not task-dispatch authorization.

## M4.2 remote Rust task execution

M4.2 adds an explicit `remote` workflow-execution mode. M3 `enabled`/`local`
mode and its in-process handler pool remain unchanged. Remote-mode workflow
rows are tagged `REMOTE` by additive migration; legacy and default-created
workflows remain `LOCAL`. The local claimant selects only LOCAL rows and remote
claim API selects only REMOTE rows. There is no fallback between executors.

The standalone worker opts in with `AGENTRIX_WORKER_EXECUTION_ENABLED=true`.
Registration must include the negotiated `task_execution_v1` protocol feature
and its compiled handler IDs. On each claim, the coordinator intersects the
persisted worker registration with a coordinator-side allowlist of handlers
registered through the explicit remote-pure registration API. Capability
advertisement alone never authorizes execution. M4.2 currently permits only
pure handlers: no remote external-effect intent or reconciliation channel is
implemented, so effectful handlers are not dispatched.

Claiming reuses the M3 transaction: lock active registration and candidate
workflow/step, check DB-time registration expiry, capacity, handler match,
sequential order, retry due time, and workflow cancellation; create an attempt
with a fresh fencing token and persisted registration generation; and append
the claim event atomically. A step cannot be claimed by the local pool because
the persisted mode partitions candidate queries. `NEEDS_ATTENTION` workflows
remain non-claimable. Claims are one step at a time even when a worker advertises
more concurrency; independent workflows can execute concurrently within the
worker's persisted `max_concurrency`.

An assignment contains only workflow/step/attempt identifiers, handler,
step input, stable operation ID, attempt number, registration generation,
fence, lease expiry, retry policy, and execution timeout. Start notification,
step-heartbeat renewal, and result submission each validate the current worker
registration generation and authentication fingerprint and the active attempt
fence/lease in PostgreSQL. PostgreSQL time, not worker timestamps, decides
lease validity. Registration and step leases are separate and both are needed
for a remote commit.

Successful and known-failure result submissions run through the existing M3
transactional transition/retry functions. A bounded receipt containing the
typed outcome fingerprint and original acknowledgment is inserted in the same
transaction. An exact retry gets the saved acknowledgment marked duplicate,
without a second transition or event; a conflicting body is rejected. The
receipt never bypasses active registration and fencing validation. A lost
response is an ambiguous HTTP acknowledgment, not evidence of an external
effect. Remote effectful handlers are excluded until an equivalent safe M3.4
intent/outcome/reconciliation protocol is exposed remotely.

Workers execute only trusted handlers compiled into their binary. The current
reference binary includes `json.identity` and a test-only delay fixture. Tasks
are bounded by a worker `JoinSet`, request and handler timeouts, and cooperative
cancellation. A worker crash leaves a DB-time step lease; expiry creates
durable abandoned-attempt evidence and allows a later pure attempt with a
higher fence. This is at-least-once handler invocation, even for pure
operations; it is not exactly-once execution. During cancellation, no further
step is claimed, the running step's fence is invalidated, and its worker learns
lease loss on heartbeat. Coordinator restarts preserve workflow state and
worker registrations in PostgreSQL; workers retry/re-register using the M4.1
protocol. These guarantees also apply to M4.3 Python handlers using the
additive `python_execution_v1` feature. Python workers use a bounded async
runtime and a bounded thread pool for synchronous handlers; Python cancellation
is cooperative and cannot forcibly stop a running synchronous function.

## M4.3 distributed Python handlers

The Python worker is an independent `agentrix worker` process, not a second
workflow engine. It registers a locally constructed `WorkerRegistry`, claims
one task at a time per available concurrency slot, renews the step lease, runs
the matching local handler, and submits the existing fenced result envelope.
PostgreSQL remains authoritative for status, attempts, retries, lease expiry,
and result receipts. The worker has no database client.

The coordinator only dispatches `python.*` handler IDs listed in
`AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST` when the registration advertises
runtime `python` and `python_execution_v1`. This server allowlist is
independent of worker capability advertisements. The Python registry only
accepts `HandlerSafety.PURE`; the handler package is trusted operator code,
not a sandbox. No executable reference is read from workflow input.

Each handler receives workflow, step, attempt, attempt number, fence, stable
operation ID, worker ID, lease/deadline metadata, input-presence information,
and a cooperative cancellation event. It does not receive the coordinator
credential. Async handlers observe task cancellation; synchronous handlers
run on a bounded thread pool and cannot be safely killed on timeout or worker
shutdown. A crashed or timed-out handler may therefore continue only while its
process remains alive; stale results are fenced out, but arbitrary in-process
side effects cannot be rolled back.

Optional LangGraph and LangChain adapters invoke locally compiled graphs or
runnables. When managed simulated tools are provided, their in-memory state is
isolated per attempt and is not durable coordinator effect evidence. An agent
that directly calls a provider, database, filesystem, or network outside this
boundary is not intercepted. M2 recordings are not automatically attached to
distributed workflow attempts, and this milestone does not provide distributed
strict replay or regression. Graph checkpoint persistence/isolation is not
implemented; do not attach a shared external checkpointer to concurrent runs.
## M4.4 managed vector retrieval and RAG evaluation
Chroma, Qdrant, and pgvector adapters are optional implementations of the
existing registered retrieval boundary. Each search is observed and may be
faulted/recorded by the current managed session. No adapter is called during
strict replay: the replay cursor returns the captured ordered retrieval
response or fails on missing, mismatched, or unavailable capture data.

Retrieval faults are declared on a managed retriever fault and scoped by
1-based invocation occurrence. The session applies bounded deterministic
transformations in configured order, seeded per fault. Fixture source objects
are not mutated. Injected delay is cooperative async sleep; cancellation
propagates. It is a test behavior, not transport-level fault simulation.
Metadata omission, truncation, stale versions, duplicate IDs and ranking
changes are present in the captured response as observed.

Ranking metrics use explicit document relevance labels. Results are
deduplicated by first occurrence; unjudged IDs receive zero relevance/gain,
and a query with no judgments is unavailable. Precision@k uses k as its
denominator even if fewer than k results were returned. nDCG uses graded
non-negative gain with logarithmic rank discount. Answer evaluation checks
literal fixture facts and citation membership only; semantic grounding,
faithfulness and prompt-injection safety are not inferred.

The support-policy LangGraph sample uses a deterministic fake model and local
fixture retriever. It can be registered as a pure Python worker handler because
it has no external effects, but the worker's attempt result is not attached to
M2 recording artifacts. Distributed replay and vector-store network isolation
are not provided.

## M4.5 observability and diagnostic evidence (locally accepted)

The coordinator keeps authoritative workflow transitions, attempts, leases,
retries, and effect evidence separate from optional diagnostic span summaries.
The additive `workflow_diagnostic_spans` table stores only bounded allowlisted
metadata and is keyed to the exact attempt, worker registration generation,
and fencing token. An authenticated upload cannot create or alter workflow
state. Exact retries of a diagnostic batch are idempotent; conflicting
retries are rejected. Operation identity is checked against PostgreSQL and
returned only as a SHA-256 reference fingerprint.

The current worker attempt span uses workflow-derived trace identity and
attempt-derived span identity. Python managed tool/model/retrieval boundaries,
LangGraph node callbacks, and supported LangChain callbacks emit bounded,
payload-free summaries. The Rust worker emits an attempt summary and optional
OpenTelemetry spans. OTLP export is disabled by default and is not a durable
execution dependency. Upload is best-effort after result submission; an upload
or exporter failure cannot rewrite the already persisted result. No heartbeat
is persisted as an unbounded diagnostic event.

Timeline ordering uses persisted database receipt timestamps with stable
source/sequence/attempt tie-breakers. Buffered spans have no asserted operation
occurrence timestamp; timeline output separates `occurred_at` from
`recorded_at`. Trace completeness records the bounded worker's declared
capture status, not universal instrumentation coverage. Missing telemetry
remains missing. These summaries are not M2 recordings and do not make
distributed attempts replayable. Diagnostic retention defaults to 30 days and
uses bounded indexed deletion. M4.5 technical acceptance passed locally.
M4.6.1 real-process fault injections, PostgreSQL contention/recovery tests, and
selected shutdown tests pass. A transient Python worker heartbeat request used
to advance its sequence before acknowledgment, so a request lost before commit
could make its next heartbeat stale. The worker now retries the same
unacknowledged sequence and advances only after a valid response. Fatal
heartbeat loss is also raised after the worker loop exits instead of being
reported as a clean process stop. Deterministic regressions and final combined
process campaigns passed 30/30 standard, 10/10 below-normal-priority, and 10/10
with 50 ms proxied task delay. Earlier pre-fix failures remain recorded; exact
heartbeat error codes were not retained for every occurrence. These checks do
not change the at-least-once execution contract.
See `docs/M4_OBSERVABILITY_ACCEPTANCE.md` and
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md` for evidence and limits.

## M4.6.1 crash and recovery evidence

Real independent processes exercised registration acknowledgment loss, claim
response loss, interrupted lease renewal, result commit with lost
acknowledgment, diagnostic-upload loss, worker termination during renewal,
coordinator restart during active claims, and termination of coordinator
PostgreSQL sessions. Recovery assertions use persisted attempt history,
registration generation, and fencing identity. They verify one authoritative
result/event for duplicate submission, stale-result rejection after a new
fence, diagnostic failure isolation, and reconnection without losing durable
work. These are failure-specific observations, not an exactly-once execution
claim.

The PostgreSQL tests exercise bounded connection acquisition, statement
timeouts, row-lock waits, deadlock victim rollback, transaction rollback and
retry, and visibility through a replacement connection pool. The independent
container restart test covers a running Python workflow. They do not model
every network partition or database failover topology.

The liveness assertion now records worker IDs/PIDs, coordinator PID,
registration generations, heartbeat/lease snapshots, stage markers, and
persisted attempt identities. A delayed pre-fix run identified a Python worker
whose registration expired after coordinator restart; its log showed an OTLP
connection refusal and a subsequent registration rejection. Deterministic
worker tests reproduced the lost-heartbeat-sequence gap and the clean-exit
handling of fatal heartbeat errors. Both were fixed, then 30 standard, 10
below-normal-priority, and 10 delayed real-process repetitions passed. Earlier
pre-fix failures remain preserved as adverse evidence, and the exact heartbeat
error response was not retained for every old occurrence. Telemetry remains
best-effort: bounded exporter queues and shutdown prevent export from becoming
workflow authority, while exporter queue/drop counts are unavailable in the
configured SDKs.

## M5.2 durable workflow graphs and local replay evidence

M5.2 graph dependencies gate step eligibility while preserving serial dispatch.
For graph-mode creation, every step supplies an explicit ID and a
`depends_on` array; an empty array denotes a root. Omitting that field on all
steps preserves the legacy ordinal chain. Mixing omitted and explicit
dependency lists is invalid. Rust validates graph topology and persists edges
transactionally with the workflow. The SQL constraints scope each edge to the
same workflow. Existing rows receive ordinal predecessor edges in migration.

The scheduler considers a step ready after all its persisted prerequisites
complete, then selects the lowest eligible ordinal. It retains the existing
single active attempt per workflow. Dependency edges do not pass predecessor
outputs to successors, and users cannot edit a graph after submission. Retry,
fencing, cancellation, and attempt history remain governed by the existing
durable state machine.

The graph inspection API returns only persisted node identity/order and edge
evidence. The browser obtains status from the existing authoritative step
projection and keeps the graph, event timeline, and diagnostic trace as
separate views. It does not infer missing graph edges from event timestamps.

M2 replay comparison remains a Python-local flow. `agentrix regress
--save-artifact` writes one bounded schema-v1 envelope containing the typed
regression result. The console can import this file locally and shows only its
allowlisted value-free evidence. Import does not execute an agent, invoke the
replay engine, upload content, or persist it in browser storage. Strict replay
still protects only managed Agentrix calls, not direct calls made by trusted
Python code. It does not reconstruct final durable workflow state or reevaluate
assertions.

Workflow metrics remain a query over one workflow's persisted attempts and
retained diagnostic spans. Queue-wait and result-submission boundaries are not
recorded, so their metrics remain null. Cost is unavailable because durable
model token usage and a versioned pricing source are absent.


## M7 policy-gated durable execution

A workflow may opt into a schema-v1 `WorkflowPolicy` containing a policy ID, positive policy revision, an explicit default decision, and at most 128 exact handler-ID rules. Each decision is `ALLOW`, `DENY`, or `REQUIRE_APPROVAL`. Exact rules override the explicit default; duplicate handler rules, unknown fields/versions, malformed identifiers, and over-limit policies fail closed. There is no expression evaluation. Workflows without a policy use the existing M6 execution path.

The coordinator persists the immutable policy snapshot with the workflow. An operation fingerprint covers a versioned domain, workflow ID, step ID, stable operation key, exact handler ID (or null), effective persisted step input, policy ID/version, and canonical policy fingerprint. Rule ordering is normalized because it has no precedence. A changed input, handler, operation key, or policy snapshot cannot reuse an old decision.

For `DENY`, the coordinator marks the protected step failed without invoking its handler. For `REQUIRE_APPROVAL`, a request and `REQUESTED` event are committed to PostgreSQL and the step moves to `WAITING_APPROVAL` without an active lease or attempt. An authenticated decision atomically changes the request once; a repeated identical decision ID/fingerprint returns the original decision, while a conflicting or stale version conflicts. Expiry and changed bindings become durable `EXPIRED` or `SUPERSEDED` transitions. Cancellation supersedes a pending request. PostgreSQL history, not browser state or workflow completion, is authoritative.

After approval, a claim can be issued, but the coordinator revalidates the persisted policy and operation binding in the transaction that marks handler start. It validates the current lease and execution fence before writing an immutable attempt authorization receipt. A stale claim cannot write that receipt. Once an authorized handler has started, expiration does not retroactively erase that attempt's authorization; completion still requires its valid lease/fence. Retries require a fresh claim/start check. Remote Python handlers remain limited to the existing explicitly trusted pure-handler path; M7 does not add remote external-effect support.

An approval grants permission to attempt one bound operation. It is distinct from handler dispatch/start, step completion, provider effect commit, response, and acknowledgment. If a supported effectful handler commits externally and loses its acknowledgment, M6 reconciliation/idempotency rules still apply; approval never proves effect success and does not permit automatic retry of an ambiguous non-repeatable operation.
## Operational metrics and execution evidence

The control plane derives terminal activity from workflow_runs.completed_at
and starts from the append-only workflow.started event. Attempt execution and
retry rates come from durable attempt numbers/start times, while persisted
step.retry_scheduled events are separate scheduling evidence. DB-ready backlog
means work eligible by persisted dependency, retry-due, live lease, approval,
and serial-workflow state. It does not measure compatible live workers or
capacity, so it is not current dispatchable capacity. A waiting approval is
never runnable. Diagnostic spans are best-effort and
remain separate from workflow events and the workflow DAG. Missing observations
remain unavailable rather than inferred from current state. See
docs/REAL_METRICS_ACCEPTANCE.md for formulas, time windows, and sample rules.
