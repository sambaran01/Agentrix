# Architecture decisions

These are initial proposed/accepted design constraints for the documentation baseline. Revisit with a dated ADR when implementation evidence requires change.

## ADR-001 — Python-first local testing
**Decision:** M1 is Python-only, with no required services. **Reason:** enables fast, testable integration with existing agents. **Tradeoff:** does not yet offer durable recovery.

## ADR-002 — Go for durable coordination (SUPERSEDED)
**Status:** Superseded by ADR-011 on 2026-10-23.
**Historical decision:** The original plan selected Go for M3 workflow scheduling and recovery, citing explicit concurrency and deployment simplicity. That plan is retained here to explain the architecture change; it is no longer an active implementation direction.

## ADR-003 — PostgreSQL is authoritative
**Decision:** M3 workflow state, leases, and events are persisted in PostgreSQL transactions. **Tradeoff:** operational DB requirement starts M3.

## ADR-004 — Redis only for later coordination
**Decision:** Redis Streams enters in M6 as a wake-up/delivery layer, not the sole source of truth. **Reason:** duplicate delivery and crash recovery must resolve against PostgreSQL.

## ADR-005 — Optional framework adapters
**Decision:** Core SDK has no mandatory LangGraph/LangChain dependency. **Reason:** avoid framework lock-in and clarify interception capabilities.

## ADR-006 — Strict recorded replay
**Decision:** Replay fails on missing captured outputs and never silently calls live services. **Reason:** reproducibility and safety. **Limitation:** hidden external calls may be outside capture boundary.

## ADR-007 — No universal exactly-once effects
**Decision:** State idempotency/reconciliation guarantees per tool. **Reason:** DB transactions cannot atomically commit arbitrary third-party side effects.

## ADR-008 — Dashboard after runtime evidence
**Decision:** React UI starts M5. **Reason:** prioritize reliable data and CLI contracts before visualization.

## ADR-009 — Versioned YAML and JSON
**Decision:** Scenario and event schemas carry explicit versions. **Reason:** durable artifact compatibility.

## ADR-010 — Bounded scenario YAML input
**Decision:** M1.2 accepts one UTF-8 YAML document up to 1 MiB and collection nesting up to 64 levels, and rejects YAML aliases. **Reason:** aliases can create shared, cyclic, or expansion-heavy object graphs that are not JSON trees; deeply nested input can consume parser stack. Fixed bounds keep local validation predictable. **Tradeoff:** unusually large or deeply nested authoring data must be simplified or split, and YAML anchors cannot be reused through aliases.

## ADR-011 — Rust Durable Execution Engine (2026-10-23)
**Status:** Accepted; supersedes ADR-002. Applies to M3–M6 and does not change M1/M2 implementation or completion status.

### Context
M1/M2 need fast local testing and direct access to the Python agent ecosystem. M3 onward needs durable workflow lifecycle management, scheduling, worker leases, checkpointing, crash recovery, and backend APIs over PostgreSQL. The previous decision selected Go for this future control plane; no Go implementation or Go-specific dependency exists in the repository.

### Decision
Use stable Rust for the M3 durable coordinator, scheduler, and backend APIs. Use Tokio for asynchronous orchestration, Axum for HTTP APIs, tower/tower-http for HTTP middleware, SQLx with SQLx migrations for PostgreSQL access, Serde and serde_json for serialization, thiserror for library/domain errors, anyhow for application-level error context, tracing and tracing-subscriber for structured logging, and OpenTelemetry beginning in M5. Do not add dependency versions or a Cargo workspace until Rust implementation begins.

PostgreSQL remains the authoritative state store. Redis Streams enters only in M6 for distributed wake-up/delivery coordination; it is never the source of truth. The initial coordinator/worker boundary is versioned HTTP/JSON. Tonic and Prost remain optional future RPC choices only if measured protocol needs justify them.

### Rationale and boundaries
Rust is selected for the durable systems layer because ownership, explicit types, and compile-time checks fit the need to model concurrent workflow state, leases, and cancellation boundaries carefully. Tokio and Axum provide one Rust async runtime and HTTP service stack for the coordinator. SQLx keeps PostgreSQL transactions and migrations in the Rust service boundary while PostgreSQL supplies durable recovery truth.

Python remains responsible for the SDK, AI agent and LLM integrations, LangGraph/LangChain adapters, scenario validation, local testing, simulation, fault injection, evaluation, recording/replay, and Python worker execution. This preserves the Python ecosystem boundary and the completed M1 work. Rust calls Python workers only through explicit, versioned service contracts. Do not port the SDK or add PyO3/native bindings under this decision.

### Tradeoffs and limits
Compared with the former Go plan, Rust imposes greater ownership/lifetime, async, compile-time, and onboarding complexity and may lengthen implementation cycles; Go can be simpler for teams familiar with its deployment and concurrency model. Rust provides memory-safety and type-system tools, but neither language is automatically faster or more reliable for every workload. Performance, resource use, and operational behavior must be measured in the actual M6 benchmark. Memory safety does not replace authorization, transaction design, idempotency, reconciliation, fencing, or security review.

### Milestone impact
M1/M2 remain Python-first with Python-only current CI. M3 introduces the Rust/Tokio/Axum/SQLx coordinator and PostgreSQL persistence. M3 starts with sequential Rust handlers; M4.3 adds pure, allowlisted Python handlers over HTTP/JSON. Earlier roadmap text assigned M4.4–M4.6 to permission and approval enforcement; that scope is superseded by ADR-030, which assigns M4.4 to RAG reliability, M4.5 to observability, and M4.6 to release hardening. Permission and approval enforcement is deferred. M4.5 owns Rust inspection APIs and optional OpenTelemetry export; M5 adds the React/TypeScript dashboard; M6 adds Redis Streams coordination and horizontal workers. Milestone status and exit criteria are otherwise unchanged.

## Pending owner decisions
- Choose license for the fresh repository.
- Designate private vulnerability reporting contact before public release.
- Consider tonic/Prost only if measured needs justify replacing or supplementing the initial versioned HTTP/JSON worker protocol.
- Define hosted/multi-tenant requirements only if a hosted product is approved.

## ADR-012 — Strict Assertion Equality and Report Failure Semantics (2026-10-23)
**Status:** Accepted for M1.6; applies to Python scenario assertions and local reports.

### Context
Scenario v1 assertions compare JSON-compatible values and use committed-effect evidence. Python's native equality considers `True == 1` and `1 == 1.0`, and missing object keys otherwise risk appearing identical to JSON `null`. Reports are mandatory M1.6 run artifacts, but local filesystems can reject writes or artifacts can exceed configured bounds.

### Decision
Use recursive type-strict JSON comparison: JSON booleans, integers, floats, strings, arrays, objects, and null are not coerced. A missing path has an explicit `observed_present: false` marker and fails even when the expected value is null. `max_tool_effects` counts only matching committed effect records and includes supporting effect IDs and commit-event IDs where available. Report readers reapply field-name redaction and reject lifecycle states the runner cannot produce.

Persist version-1 run reports atomically under `.agentrix/runs/<canonical-run-uuid>/report.json`, with a 2 MiB serialized artifact cap and default sensitive-field redaction. If persistence fails after a completed assertion evaluation, an otherwise `PASSED` or `FAILED` result becomes `ERROR`; pre-existing execution errors and timeouts remain primary and surface `report_error` separately. In-memory results are not redacted; persisted reports are.

### Tradeoffs
Strict integer/float distinction is predictable and avoids Python coercion surprises but means an integer `1` assertion does not match observed float `1.0`. Redaction is name-based and conservative, not a substitute for choosing safe scenario data or external artifact access controls; secrets under ordinary field names or in free-text values may remain. Reports are unsigned local artifacts and are not tamper-proof. The size cap rejects large reports rather than truncating evidence, but does not cap all memory used to construct them. Final-state assertions rely on the final snapshot and do not claim event provenance where events lack state paths.

### Milestone impact
M1.6 adds evaluation and report modules, result status integration, and SDK report-path configuration. M1.7 remains responsible for the end-to-end execution/report CLI and demo; no execution command is added here.

## ADR-013 — Installed Agent Entry Points for the CLI (2026-10-23)
**Status:** Accepted for M1.7; applies to local CLI agent discovery.

### Context
The CLI needs to resolve `scenario.agent` to Python code without allowing scenarios to name arbitrary modules or expressions. SDK callers already have explicit in-process agent and tool registration; the standalone CLI needs an installable extension boundary that supports third-party packages.

### Decision
Use the Python package entry-point group `agentrix.agents`. Each entry point is named for the scenario's agent identifier and loads a synchronous registration callable receiving an `Agentrix` instance. The selected plugin registers the named agent through `app.register_agent()` and explicitly registers the simulated tools it needs. The CLI loads only the exact matching entry point; missing or duplicate names fail closed. YAML is never used as an import path.

### Tradeoffs
Installed agent code runs with the invoking user's privileges and is not sandboxed. This preserves the minimal Python SDK interface and third-party extensibility without a new plugin dependency, but CLI users must trust installed packages. Direct SDK registration is unchanged.

### Milestone impact
M1.7 includes the entry-point protocol, reference refund plugins, and CLI documentation. No change is made to M1.1–M1.6 execution or scenario schema v1.

## ADR-014 — Seal Simulation Sessions at Run Finalization (2026-10-23)
**Status:** Accepted for the M1 final audit; applies to the local Python runner and registered simulated-tool boundary.

### Context
An agent can return while a detached `asyncio` task is still awaiting a registered simulated tool. Previously, the runner could snapshot and persist a successful result before that handler completed, allowing a later effect commit to disagree with the report.

### Decision
Seal the per-run simulation session before snapshotting results. Detect and record unfinished registered tool calls, request cancellation, and reject any effect commit that resumes after closure. If the agent otherwise completed successfully with unfinished tool calls, classify the run as `ERROR` (`unfinished_tool_calls`), not `PASSED`. External cancellation of the runner also closes the session before propagating cancellation.

### Tradeoffs and limits
This prevents late commits to the in-memory simulation ledger and makes the run/report evidence consistent. Cancellation remains cooperative: a handler may suppress it and continue running, and Python code outside the registered tool boundary is neither sandboxed nor controlled. The runner cannot determine whether an already-completed fire-and-forget result was consumed, so agent authors should await tool calls and use structured concurrency; this is not a process-isolation guarantee.

### Milestone impact
This is a reliability fix within completed M1 runner/simulation behavior. It adds no M2 recording, replay, adapter, or regression functionality.

## ADR-015 — Versioned Managed-Tool Recordings (2026-10-23)
**Status:** Accepted for M2.1 recording; replay semantics are extended by ADR-016.

### Context
M2 needs enough observed execution evidence for a later strict offline replay, but
the current Python runtime only has trustworthy visibility at explicitly
registered Agentrix tool boundaries. Direct HTTP, LLM SDK, and other calls may
bypass those boundaries. Tool responses alone also cannot prove whether a
simulated side effect committed; the M1 effect ledger is the authoritative source.

### Decision
Add an opt-in, per-run capture hook used by `Agentrix.run(record=True)` and
`agentrix test --record`. Persist strict schema-v1 recordings under
`.agentrix/recordings/<recording-uuid>/recording.json`. Capture one ordered
interaction for each registered-tool invocation, including canonical request
arguments, observed response or structured error, invocation/attempt/event IDs,
timing, outcome, and effect IDs selected from actual effect-ledger records.
Capture runs independently from assertion success and scenario status.

Use `agentrix-json-v1`: strict JSON types, sorted object keys, stable compact
serialization, finite floats only, no implicit conversions, preserved array
order, and distinct integer/float and boolean/integer values. Python shortest
round-trip float spelling preserves negative floating zero. This format is not
claimed to implement RFC 8785; schema/canonicalization versioning is required
before any future cross-language matching.

`COMPLETE` means every interaction observed through the managed tool boundary has
a terminal record and capture limits omitted none. It does not imply interception
of calls outside Agentrix or availability/replayability of all payloads. In-flight
calls at session close make a recording `INCOMPLETE`; capture or persistence
failure is `FAILED`. Sensitive field-name matches and idempotency keys are stored
as explicit unavailable payload markers, not placeholder JSON values. Readers
revalidate and re-redact local files. Recording is disabled by default and
recording failures are reported separately from scenario outcomes.

### Tradeoffs and limits
This explicit boundary preserves simulator semantics and avoids monkey-patching,
but cannot claim complete application-level tracing for agents with direct
external operations. Whole-payload omission when one sensitive field is present
is conservative and can make later replay impossible; field-name redaction still
does not detect secrets in ordinary values or free text. The versioned canonical
format is deterministic on the supported Python runtime, not a cross-language
canonical-number standard. Atomic local writes and size limits do not provide
encryption, tamper evidence, race-free filesystem isolation, or process-memory
limits.

### Milestone impact
M2.1 adds recording models, capture, safe local persistence/reading, SDK/CLI
opt-in, and tests. At the time of this decision, M2.2 replay and later M2 tasks
remained separate; M2.2 replay is subsequently specified in ADR-016.

## ADR-016 — Strict Offline Replay Boundary (2026-10-23)
**Status:** Accepted for M2.2; M2.3 is subsequently implemented under ADR-017.

### Context
M2.1 recordings capture only calls made through the managed-tool boundary.
Recorded response success does not establish a committed effect, and the
recording does not contain state transitions or scenario assertion definitions.
The original schema also did not retain scenario input, which is required to run
the same registered agent without asking the CLI for a second scenario file.

### Decision
Add an explicit replay mode that reads and validates the bounded schema-v1 JSON
artifact, requires `COMPLETE` capture, checks `agentrix-json-v1`, and rejects any
unavailable/redacted agent input, request, idempotency key, or successful response.
New captures include an optional canonical agent-input payload and a
canonicalization-version field, both additive in schema v1; old schema-v1 files
remain readable but are replay-unavailable when input is absent. Sensitive input
is passed through the existing redaction policy.

Run the registered agent with a replay-only implementation of `context.tools`.
Match one contiguous ordered cursor by tool identifier, exact canonical request,
idempotency key, and recorded outcome. A mismatch poisons that cursor and fails
closed; there is no simulation registry or live-handler fallback. Recorded
responses and typed errors are returned/raised as observed. Concurrent calls
consume in the order they reach the managed boundary, matching capture sequence;
the scheduler order itself is not promised deterministic.

Expose historical effect IDs as source-run evidence and an empty set of newly
committed effects. Do not recreate effects, state, or assertions. `REPLAYED`
means a valid agent return with every captured interaction consumed; it is not a
scenario `PASSED` result. Divergence and agent errors remain distinct.

Keep M2.1's forced idempotency-key redaction. Therefore recordings containing
such keys (including the safe refund demonstration) are intentionally unavailable
for strict replay under this policy. Do not trade privacy for demo replayability.
The CLI resolves the recorded agent via the existing trusted installed entry
point; plugin code is not sandboxed. Replay only blocks live calls made through
Agentrix's own managed tool boundary and is not network isolation.

### Tradeoffs and limits
Requiring exact payload availability prevents false replay claims but means many
redacted captures, all key-bearing captures under the present policy, and older
recordings cannot run. Reusing schema v1 for optional additive fields preserves
existing file readers while making missing inputs explicit; canonicalization has
its own version so future changes fail closed. The evidence model cannot recreate
final state or reevaluate assertions, and interaction matching does not promise
deterministic scheduling for arbitrary concurrent agent code.

### Milestone impact
M2.2 added typed replay results/errors, safe preflight, SDK replay, CLI replay,
tests, and documentation. M1/M2.1 behavior remains unchanged except that newly
created recordings also capture redacted agent input. ADR-017 later adds M2.3
regression comparison; at the time M2.4–M2.6 remained future work. ADR-018
subsequently accepts the M2.4 LangGraph integration. No model-provider
interception, Rust service, or network sandbox is introduced here.

## ADR-017 — Evidence-Aware Regression Over Strict Replay (2026-10-23)
**Status:** Accepted for M2.3; subsequent milestone status is tracked in the roadmap.

### Context
M2.2 can reproduce only managed tool interactions; recordings do not contain
source agent output, final-state transitions, or assertion definitions. A
comparison that treats a replay return or historical report as proof of current
assertion/state equivalence would overstate its evidence.

### Decision
Implement `Agentrix.regress()` and `agentrix regress` by invoking the existing
strict replay engine and comparing its managed-interaction result plus validated
replay output. Load source output only from the schema-validated run report
linked by `source_run_id`, verifying run, scenario, schema version, and agent
identity. Compare JSON with `agentrix-json-v1`; keep strict types and emit
bounded value-free JSON Pointer differences. A missing, invalid, or redacted
output is unavailable, not a match.

Managed interactions are always required. By default, agent output is also
required. A caller may select a different optional required set; an explicit
set replaces the output default. Assertion and final-state categories are
unavailable because replay does not reevaluate assertions, create a new effect
ledger, or reconstruct state. Source report assertions/effects/state remain
historical evidence only.

Status precedence is `ERROR` for replay/agent execution errors, `DIVERGED` for
strict interaction mismatch, `UNAVAILABLE` for unavailable required evidence,
`REGRESSION` for any difference in compared evidence (including optional
categories), then `MATCH`. Optional unavailable evidence is reported but does
not block a match. `MATCH` is scoped to available required categories.

### Tradeoffs and limits
Using source run reports avoids a breaking recording-schema change but makes
output comparisons depend on a separately persisted, unsigned local artifact.
Field-name redaction can make output unavailable and does not detect all
secrets. Bounded comparison limits may make large outputs unavailable. Strict
replay remains sequential-cursor based for concurrent calls and does not
sandbox plugins or direct network traffic. This is not a multi-scenario suite or
CI baseline manager.

### Milestone impact
M2.3 adds the regression models, bounded comparator, SDK and CLI entry points,
tests, and documentation. It does not alter M1/M2.1/M2.2 contracts, replay
semantics, or effect/state evidence. Later M2 milestones remain separately scoped.

## ADR-018 — Optional LangGraph Adapter (2026-10-23)
**Status:** Accepted for M2.4.

### Context
Agent developers need to exercise existing LangGraph graphs through Agentrix
without replacing Agentrix's runner or weakening the explicit managed-tool
boundary. Framework dependencies must remain optional so core validation,
simulation, recording, replay, regression, and CLI use do not require
LangGraph/LangChain Core.

### Decision
Provide `agentrix[langgraph]` with compatible LangGraph 1.x and LangChain Core
1.x ranges. `LangGraphAgent` adapts a compiled graph's async `ainvoke` to the
existing async agent protocol, with explicit input/output mapping and deep-copied
initial state/config per run. Reject compiled graphs with a configured
checkpointer because Agentrix cannot establish isolation of external persisted
state. Graph nodes may use the run-scoped `ExecutionContext` directly or call
`make_agentrix_tools()` wrappers in a LangGraph `ToolNode`; wrappers use the
framework's injected per-invocation runtime context and forward exclusively to
Agentrix `context.tools`.

Simulation, argument validation, invocation limits, faults, effect accounting,
recording, replay, and regression remain owned by the existing Agentrix
subsystems. No simulator, capture format, replay matcher, or regression engine
is duplicated. Graph-internal transitions and calls outside managed tools are
not intercepted or recorded. Replay preserves sequential-cursor matching and
redaction-related unavailability; it never invokes source tool handlers.
Reference safe/unsafe refund graphs use the existing scenarios and tools.

### Tradeoffs and limits
The adapter supports async compiled graphs and public LangGraph/LangChain Core
interfaces but does not promise compatibility with every community extension or
graph state shape without explicit mapping. External checkpointers and other
graph-side resources are not automatically isolated. User graph/plugin code is
trusted Python, not sandboxed; direct provider/network calls remain possible.
M2.4 does not add LLM/provider integrations, tracing of graph-internal state,
or a network interception layer.

### Milestone impact
M2.4 adds an optional integration package surface, managed-tool wrappers,
reference graphs/scenarios, tests, and documentation. Core dependencies and the
M1–M2.3 execution/recording/replay/regression contracts remain unchanged. At
the time of this decision, M2.5 managed model/retrieval boundaries and M2.6
multi-run comparison/provenance and regression CI enforcement remained future
work.

## ADR-019 — Managed Model and Retrieval Boundaries (2026-10-23)
**Status:** Accepted for M2.5.

### Context
Agentrix already observes simulated tools, but agents may also depend on model
inference and retrieval results. Intercepting provider SDKs or vector-store
clients globally would be fragile, blur trust boundaries, and make strict replay
unsafe. Existing recordings and replay are tool-only schema v1.

### Decision
Add narrow provider-neutral `ModelRequest`/`ModelResponse` and
`RetrievalRequest`/`RetrievalResponse` contracts and explicit per-`Agentrix`
registries. Agents call `context.models.generate(provider_name, request)` and
`context.retrievers.search(retriever_name, request)`. Model and retrieval calls
use the runner's run-scoped managed-services session, one fault schedule, call
budgets, capture sequence, and existing replay/regression subsystem. They are
observations, not business effects. Model/retrieval payloads are strict JSON and
bounded to 256 KiB; this canonicalization is Agentrix `agentrix-json-v1`, not an
RFC 8785 claim.

The deterministic fake provider and fixture retriever are core/offline. The
optional `openai` extra supplies one tested adapter using `AsyncOpenAI`; it reads
`OPENAI_API_KEY` from the environment, requires explicit registration, applies a
timeout, and defaults to zero automatic retries. No provider fallback occurs.
Real provider execution is never used in acceptance tests. No Qdrant/vector DB
is introduced.

Recording schema v2 tags each interaction with boundary kind and operation;
the v1 reader and tool replay remain supported. V2 replay validates captured
model/retrieval contract shapes and reuses the existing strict sequential
matching cursor. It returns captured outcomes and never calls provider or
retriever implementations. Redacted/unavailable values fail closed. Regression
reuses replay. `citations_supported` verifies observed document-ID membership
only, not semantic grounding. New call limits count boundary requests, not
external calls bypassing Agentrix.

### Tradeoffs and limits
The abstraction deliberately omits framework-specific orchestration and vector
databases. Concurrent calls are ordered by managed boundary arrival, not a
portable scheduler guarantee. Existing field-name redaction does not find
credentials or PII embedded in prompt/document text; opt-in recordings can
contain those values. Live providers may retain/log requests outside Agentrix's
control. Trusted agent code can still make direct unmanaged network calls, so
strict replay is not network isolation. Citation-ID membership is not proof of
factual support. These limits are documented rather than hidden behind a judge
or success-shaped fallback.

### Milestone impact
M2.5 adds `managed/`, typed scenario faults/limits and output/citation checks,
recording schema v2, strict replay support for model/retrieval, offline RAG
scenarios, an optional OpenAI extra, tests, and documentation. M1 and M2.1–M2.4
contracts remain supported. M2.6 release hardening is tracked by ADR-020.

## ADR-020 — M2.6 Integration Hardening and Release Verification (2026-10-23)
**Status:** Accepted for M2.6.

### Context
M1 and M2.1–M2.5 are implemented locally, but their combined behavior needs
independent acceptance evidence across simulation, recording, replay, regression,
LangGraph, managed model/retrieval, packaging, security boundaries, and CLI
contracts before M2 can be considered a local release candidate. An earlier
roadmap draft described M2.6 as multi-run baselines and provenance comparison;
those capabilities are not implemented and must not be inferred from existing
single-recording regression support.

### Decision
Use M2.6 for cross-milestone integration hardening, focused defect fixes,
reproducible acceptance tests, clean core/all-extras wheel installation checks,
installed CLI checks, dependency auditing, CI readiness, and a release-readiness
document. Keep M1 and M2.1–M2.5 public behavior intact. Mark M2.6 complete only
after local gates pass, and report hosted CI independently.

The report artifact root is now checked for symbolic links on both read and
write, matching recording storage. A requested recording is finalized with
observed cancellation evidence before caller cancellation propagates; the
`CancelledError` includes a safe note identifying the recording ID and capture
completeness, or explaining that finalization failed. Cancellation still
propagates; no run report or successful result is fabricated.

Defer multi-run baseline management and broader prompt/model/scenario provenance
comparison to a future explicitly scoped task. Do not expose an `agentrix compare`
command until implemented and tested.

### Tradeoffs and limits
Local green checks do not establish hosted CI success, production readiness,
artifact authenticity, process sandboxing, comprehensive PII detection, or
universal network isolation. Dependency audits are point-in-time and depend on
the vulnerability data available to the tool. Source-checkout scenario YAMLs
remain examples and are not embedded in the wheel.

### Milestone impact
M2.6 changes tests, CI, consistency documentation, and two bounded safety paths;
it does not add product execution features or begin M3. All previous milestone
statuses remain unchanged. M3 remains not started.

## ADR-021 — M3.1 Rust Coordinator Foundation (2026-10-23)
**Status:** Accepted for M3.1 infrastructure. This begins Rust implementation
without changing Python M1–M2 ownership or behavior.

### Context
M1–M2 are locally verified Python tooling for agent testing and replay. M3 must
introduce the Rust control plane incrementally without prematurely adding a
database, scheduler, worker protocol, or durable execution claims. Developers
need a reproducible Rust workspace, safe local service startup, and stable health
contracts before durable workflow work begins.

### Decision
Create a Cargo workspace with two crates only. `agentrix-core` contains shared
UUID-backed `WorkflowId`, `RunId`, `StepId`, and `WorkerId` types, strict canonical
parsing/Serde serialization, and typed parse errors; it has no HTTP dependencies.
`agentrix-coordinator` owns configuration, Axum routes, sanitized API errors,
request tracing, logging setup, and bounded graceful shutdown. The workspace
uses stable Rust and commits `Cargo.lock`; dependency resolution is compatible
with Rust 1.85 or newer. The local implementation uses Tokio, Axum, Serde,
serde_json, thiserror, anyhow, tracing/tracing-subscriber, and tower-http.

The process exposes `GET /health/live`, `GET /health/ready`, and `GET /version`.
Readiness means only that the stateless coordinator can serve HTTP. The default
bind is `127.0.0.1:8080`; M3.1 rejects non-loopback binds because it has no
authentication. `AGENTRIX_*` settings are parsed and validated before binding.
Ctrl+C is handled on Windows and Unix; SIGTERM is handled on Unix. Active
requests are drained only until the configured shutdown deadline.

Add an independent stable-Rust CI job for formatting, Clippy, tests, and build.
The Python job remains unchanged and does not require Cargo. PostgreSQL/SQLx,
workflow persistence, scheduling, worker communication, leases, retries, and
distributed execution remain unimplemented.

### Tradeoffs and limits
The separate workspace preserves the existing uv project and Python package
metadata. UUIDs give a stable cross-language identifier representation, while
the strict parser accepts only lowercase hyphenated strings. The coordinator is
health-only and stateless; its readiness is not dependency readiness. Loopback
binding limits accidental exposure but is not a substitute for authentication
once business routes exist. Shutdown timeout is best effort; work still active
at the deadline may be dropped. A Cargo lockfile makes crate resolution
reproducible but does not pin the stable compiler itself.

### Milestone impact
M3.1 established workspace and service infrastructure. At the time ADR-021 was
accepted, M3.2–M3.6 had not started; see the roadmap for current status. Python
continues to own agent execution, testing, simulation, and the SDK. No
PostgreSQL, Redis, Python/Rust protocol, durable workflow behavior, or M4–M6
capability was introduced by that M3.1 decision.

## ADR-022 — M3.2 PostgreSQL Persistence and Workflow State (2026-10-23)
**Status:** Accepted for M3.2 persistence foundation only.

### Context
M3.1 provides a stateless, loopback-only Rust coordinator. Durable workflow
metadata now needs a transactional source of truth before scheduling or worker
execution begins. Persistence must preserve strict lifecycle state, events,
and restart visibility without implying that unfinished workflows can run.

### Decision
Use PostgreSQL as the authoritative store and SQLx 0.8.6 with embedded,
versioned SQL migrations. SQL statements are parameterized and runtime checked;
the project does not require a live database to compile. PostgreSQL integration
tests run against a dedicated disposable test database and isolated schema per
test. Migrations can be applied at startup or verified for exact applied
versions/checksums.

Persistent mode requires explicit `AGENTRIX_PERSISTENCE_MODE=postgres` and
`AGENTRIX_DATABASE_URL`; stateless mode remains the M3.1 default. A database
URL without explicit persistence configuration fails rather than being ignored
or falling back to memory. Liveness stays process-only; persistent readiness
checks PostgreSQL. PostgreSQL timestamps use `TIMESTAMPTZ`, while unique per-run
event sequence numbers establish ordering.

Workflow and step lifecycle transitions are centrally validated in
`agentrix-core`. A transaction locks the workflow row (and then the target step
row for step changes), checks expected version and transition legality, updates
status/version, and appends the event atomically. Same-state requests with the
current version are no-ops; stale versions conflict. Initial workflow, steps,
and creation events are inserted atomically. Event history is append-only at
the database level.

The minimal HTTP surface creates and reads workflow metadata, steps, and events.
It does not expose transition mutation endpoints, input/output data, or SQL.
Workflow status writes remain repository APIs until a later task designs an
authenticated transition contract. HTTP remains bound to loopback and
unauthenticated; local processes are trusted.

### Tradeoffs and limits
SQLx runtime-checked queries avoid requiring a build-time database, but make
real PostgreSQL integration tests essential. A per-workflow row lock serializes
event allocation and transitions, prioritizing correctness over maximizing
parallel transitions within one workflow. The database statement timeout bounds
each server-side statement, not the total wall-clock duration of a multi-step
transaction. Payload limits cap each workflow aggregate at 1 MiB and initial
steps at 256. State transitions can mark workflow status without automatically
coordinating child steps; M3.2 does not execute/cascade work. A step transition
is permitted only while its parent workflow is RUNNING.

PostgreSQL preserves nonterminal records after restart, but M3.2 deliberately
does not recover, schedule, retry, or fail them. The HTTP API is unauthenticated,
has no multi-tenant isolation, and is safe only on loopback. Error persistence
accepts only constrained safe error codes, not exception messages. Database
credentials stay in environment configuration and are redacted from Debug
output; external process/environment exposure remains outside this boundary.

### Milestone impact
M3.2 added schema, repository state transitions, create/read APIs, dependency
health, PostgreSQL tests, and CI database service. It did not implement
scheduling, worker execution, leases, retries, fencing, checkpointing, recovery
policy, Python integration, or distributed execution. At ADR-022 acceptance,
M3.3–M3.6 had not started; M3.3's later scope is documented in ADR-023. M1–M2
and M3.1 contracts remain intact.

## ADR-023 — M3.3 Sequential Durable Step Execution (2026-10-23)
**Status:** Accepted for the initial M3.3 execution engine.

### Context
M3.2 stores workflow metadata and transitions but intentionally does not
execute work. M3.3 needs to schedule a bounded set of simple sequential steps
without making an in-memory queue authoritative, while surviving coordinator
and worker crashes and rejecting results from stale owners.

### Decision
Use an explicitly enabled Tokio worker pool in the Rust coordinator. PostgreSQL
remains the source of work and the authority for run/step status, attempt
history, leases, fencing generations, and event sequences. A worker transaction
locks an eligible workflow and its first non-completed step, creates a durable
attempt, assigns a database-clock lease, increments a per-step fencing token,
and appends claim/recovery events. Steps are sequential by declared ordinal;
each handler receives only its persisted JSON input. Earlier outputs are not
implicitly injected into later inputs.

Handlers are registered explicitly in Rust under validated stable identifiers.
The database stores only handler identifiers and data, never executable code.
The built-in service registers `json.identity` for local verification; library
embedders can construct a registry for trusted in-process handlers. The worker
pool is bounded, heartbeats renew only the matching unexpired owner/attempt/token,
and result/failure commits validate the same lease inside the state/event
transaction. Cancellation updates PostgreSQL first, cancels pending work, and
invalidates any active fencing generation. Unfinished leases expire and may be
reclaimed after restart.

Expired `RUNNING` steps remain in `RUNNING` state while the old attempt becomes
`ABANDONED`; a new attempt receives a greater fencing token. Handler errors,
panics, oversized/invalid outputs, and cooperative deadlines fail the workflow
under the initial policy. No automatic retry policy exists beyond reclaiming
expired leases. Workflows submitted in execution mode must contain at least one
step and every step must reference a registered handler; metadata-only mode
retains empty or handler-less workflows.

### Tradeoffs and limits
This is at-least-once handler execution. A handler may perform an external side
effect and crash before its result commits, so a later attempt can repeat that
effect. Fencing protects PostgreSQL state, not external providers; exactly-once
effects require provider idempotency or reconciliation, neither of which M3.3
provides. A lease expiry is not evidence that an old process stopped executing.
Tokio cancellation cannot undo side effects or guarantee termination of
blocking work. Handlers are trusted code, not sandboxed. Only sequential steps
are supported; no DAGs, output interpolation, checkpoints, Python dispatch,
advanced retries, or distributed queue are included. Workers poll PostgreSQL,
trading query load for simple durable discovery instead of introducing Redis.

### Milestone impact
M3.3 adds execution-specific schema for ordinals, handler IDs, leases, fencing,
and attempts; repository claim/heartbeat/commit/cancel operations; a local
worker pool and execution-enabled HTTP mode; attempts/cancel APIs; PostgreSQL
recovery tests; and CI coverage. M3.4–M3.6 remain not started. M1–M2 and
M3.1–M3.2 contracts remain preserved.

## ADR-024 — M3.4 Durable Retry and External-Effect Safety (2026-10-23)
**Status:** Accepted for the initial M3.4 execution contract.

### Context
M3.3 persists attempts and recovers expired leases, but a handler failure and a
lease expiry are not the same event. An expired lease proves only that the
coordinator cannot accept the old fencing generation; it does not prove that a
handler stopped or that an external request did not commit. Retrying an
ambiguous side effect can duplicate it, while refusing all retries makes
transient pure operations unnecessarily brittle.

### Decision
Persist a strict retry policy with each step and count every durable claim
(including lease recovery) against its bounded `max_attempts`. Use PostgreSQL
time for `next_eligible_at`, deterministic capped exponential backoff, and a
`RETRY_WAIT` step state. Only configured error categories with a retry-safe
outcome can be scheduled. Defaults remain bounded but do not retry handler
errors: three claims maximum, 1000 ms initial delay, 60000 ms maximum delay,
2x multiplier, zero jitter, and no retryable categories.

The default safety class is `NON_REPEATABLE`, including the legacy `register()`
adapter and migration defaults applied to M3.3 rows. A handler and its step
policy must agree on one of `PURE`, `PROVIDER_IDEMPOTENT`, `RECONCILIABLE`, or
`NON_REPEATABLE`. This is a trusted code contract. Each step also receives one
persisted UUID operation key that remains stable across attempts, restarts, and
fencing generations; attempt IDs and fencing tokens remain per-claim values.

Effectful handlers can declare the operation before an external call, then
record `CONFIRMED_APPLIED`, `CONFIRMED_NOT_APPLIED`, or `UNKNOWN` with structured
evidence. An explicit reconciler may query provider state but must not execute
the action. Unknown, non-repeatable outcomes move the workflow to
`NEEDS_ATTENTION`; a version-checked local resolution can record evidence and
resume or complete the workflow. Confirmed applied evidence is completed from
the ledger without re-executing the external operation. Provider-idempotent
retry is allowed only if the provider honors the stable key and the configured
error category permits retry.

Lease expiry before the handler-invocation marker is persisted is recorded as
`NOT_INVOKED`, but still consumes a claim. Once marked, recovery is
conservative: it may have reached user code. `PURE`/provider-idempotent steps
may reclaim within budget; reconciliable operations are queried on the next
claim; non-repeatable ambiguity requires attention. A timeout or database
failure never by itself proves no effect.
While PostgreSQL is unavailable, the coordinator cannot durably record that
outage. A later claim records lease expiry and classifies a started handler
conservatively; `LEASE_EXPIRED` does not prove the coordinator process crashed.

### Tradeoffs and limits
This adds an additive migration, a new step state, attempt metadata, an
external-operation ledger, and manual resolution without changing existing
workflow or step IDs. Conservative defaults can stop a legacy effectful run
that M3.3 would have blindly re-executed; this is an intentional fail-safe
behavior. Policy declarations, provider idempotency, reconciliation results,
and operator evidence are trusted and cannot be proven by the coordinator.
Cancellation and fencing do not undo or fence provider effects. Agentrix
therefore provides bounded at-least-once behavior for explicitly safe
operations, not universal exactly-once execution.

Cancellation records whether handler invocation had begun. If an effectful
handler had started without confirmed provider evidence, its external operation
is persisted as `UNKNOWN`; cancellation prevents another attempt but does not
undo or resolve that external action. The local resolution endpoint does not
resume a cancelled workflow.

### Milestone impact
M3.4 adds PostgreSQL-backed retry schedules, attempt/outcome history, stable
operation identity, transactional external-operation evidence, reconciliation,
version-checked local resolution, and PostgreSQL integration tests. Python
worker communication, Redis, DAG scheduling, dashboards, and M3.5–M3.6 remain
out of scope. M1–M3.3 behavior outside the explicit retry-safety contract is
preserved.

## ADR-025 — Python Durable Client over Rust v1 API (2026-10-23)
**Status:** Accepted for M3.5.

### Context
The Rust coordinator persists and executes only explicitly registered Rust
handlers. Python's local Agentrix runtime already provides scenarios,
simulation, recording, replay, and regression; sending Python callables through
the workflow API would blur execution ownership and falsely suggest that Rust
can run Python agents.

### Decision
Add a small optional `agentrix[durable]` HTTPX extra and an async typed client
for the existing `/v1` workflow, step, event, attempt, cancellation, and
external-operation APIs. Add only the read-only `/results` route to retrieve
persisted step output, with `has_output` to distinguish absent output from JSON
null. The client does not retry mutations. A create transport failure is
reported as ambiguous because the database transaction may already have
committed; no HTTP idempotency key is added. Retry and reconciliation state
remain Rust/PostgreSQL-authoritative. Local YAML scenarios and Python agents
remain on the local runtime path.

### Consequences
The optional dependency keeps core imports and local commands usable without
HTTPX. Strict Pydantic response models accept additive fields but reject unknown
statuses. The current binary registers `json.identity`; custom handlers must be
registered by trusted Rust code. The client can use explicit remote HTTP(S)
origins, but the coordinator remains unauthenticated and loopback-bound by
default. The optional `test-support` Rust feature provides bounded deterministic
delay/ambiguous handlers for the real cross-language acceptance test; those
handlers are not built into the default binary.

### Verification and limitations
M3.5 acceptance executes a Python client against the real Axum process and
disposable PostgreSQL, including restart, cancellation, unknown handler,
attention state, and version-checked resolution. This is not a Python worker
protocol, sandbox, multi-tenant API, request-idempotent submission system, or
exactly-once external-effect guarantee. M3.6 release hardening remains separate.

## ADR-026 — M3 Durable Execution Reliability Audit (2026-10-24)

### Context
The M3.6 review audited transaction boundaries across the Rust state machine,
SQLx repository, leased worker, retry/reconciliation logic, and M3.5 Python
client. The generic repository transition methods were too permissive: callers
could request cancellation or terminal state changes without using the
dedicated worker/cancellation/resolution transaction paths.

### Decision
Restrict generic workflow transitions to metadata-safe `PENDING → RUNNING`
and generic step transitions to `PENDING → RUNNING`. Cancellation, terminal
workflow aggregation, worker completion, and attention resolution remain in
purpose-built transactional methods with ownership/version checks and event
creation. Add test-only process termination coverage for post-create response
loss, handler execution recovery, and confirmed external-operation evidence
recovery. Keep M3.6 incomplete until critical crash boundaries are exercised.

### Consequences
Generic state APIs cannot bypass execution invariants. Workflow terminal
completion validates child-step completion; stale workers cannot replace
confirmed external-operation evidence. Process-kill tests demonstrate lease
recovery and no repeated operation for durable confirmed-applied evidence.
The audit now kills the coordinator after workflow creation commits but before
the HTTP response is written, then verifies the workflow remains queryable
after restart. This closes that local crash-test gap; hosted CI remains
unverified and no universal exactly-once guarantee is added.

### Verification and limitations
See `docs/M3_RELEASE_READINESS.md` for exact commands, versions, results,
performance observations, scanner findings, and residual limitations. Hosted
GitHub Actions has not been confirmed. The readiness report is not a production
certification.

## ADR-027 — M4.1 Authenticated Worker Registration Control Plane (2026-10-24)

### Context
M3.3 executes Rust handlers in the coordinator process. M4 needs a safe staged
path toward distributed workers, but task claiming/execution is outside M4.1.
The first step must establish process identity, capability advertisement,
heartbeat liveness, and durable lifecycle evidence without changing M3
workflow-step leases or its in-process executor.

### Decision
Add shared `agentrix-protocol` Rust wire types for `worker-protocol/v1`, plus a
separate `agentrix-worker` executable. A worker sends authenticated HTTP/JSON
registration and heartbeats to Axum; it has no PostgreSQL connection and does
not execute tasks. The control plane is opt-in and requires PostgreSQL. One
coordinator-configured bearer token authenticates all worker routes. The
coordinator hashes it with SHA-256 for constant-time fixed-size comparison and
stores only its fingerprint, never the raw token. Configuration enforces a
32–4096-byte visible-ASCII token without whitespace; operators must supply
high-entropy secrets.

Logical worker UUID, per-process instance UUID, server-issued registration
generation, credential fingerprint, and future step attempt ID remain distinct.
Identical registration retries from one live instance are idempotent; a changed
payload or competing live process conflicts. Heartbeats are transactionally
sequence-checked, renew leases using PostgreSQL time, and append lifecycle
events on state changes. Replaying the same latest heartbeat request returns a
cached duplicate acknowledgment without renewing twice. A bounded scanner
persists expiry; an `available` query also checks the DB-time lease. Generations
reject stale processes after replacement. Registration leases are independent
of M3 step leases/fencing.

The initial lifecycle is `REGISTERED`, `ACTIVE`, `DRAINING`, `EXPIRED`, and
`STOPPED`. Advertised runtime, handler identifiers, protocol features, and
concurrency are bounded descriptive metadata only. No M4.1 API claims work or
causes remote execution. Coordinator binding remains loopback-only; a worker
requires HTTPS for non-loopback URLs. Remote deployment/TLS termination is not
implemented.

### Consequences and tradeoffs
The wire contract is shared in a crate rather than duplicated between client
and service. PostgreSQL remains authoritative across coordinator restart;
workers can reconnect with a new process instance and generation after lease
expiry/stop. A shared token is intentionally simple for local development but
does not provide per-worker identity, rotation without coordination, tenancy,
or authorization over capabilities. Expiry indicates a missed lease, not
certain process death. There is no task execution, remote binding, TLS server,
Redis, or exactly-once claim in this milestone.

### Verification and milestone impact
M4.1 adds protocol/auth/config unit tests, real PostgreSQL registry and HTTP
tests, plus an explicit two-worker OS-process acceptance test covering worker
kill, expiration, generation replacement, stale heartbeat rejection, and
coordinator restart/reconnection. The test requires the disposable
`agentrix_test` database and is run explicitly/through CI. Hosted CI remains
unverified until an actual workflow completes. M4.2–M4.6 remain not started.

## ADR-028 — M4.2 Remote Rust Execution over the Worker Control Plane (2026-10-24)

### Context
M3 executes Rust handlers inside the coordinator. M4.1 supplies authenticated
worker identity, capability metadata, registration generations, and
database-time liveness leases, but deliberately does not dispatch workflow
steps. M4.2 needs a remote execution path without duplicating the M3 workflow
state machine or moving authority out of PostgreSQL. The existing M3.4
external-effect protocol is transactional but has no authenticated remote
intent/evidence API.

### Decision
Extend shared `worker-protocol/v1` with the negotiated additive
`task_execution_v1` feature and typed claim/start/step-heartbeat/result
messages. Persist an explicit `LOCAL` or `REMOTE` execution mode on workflows.
M3 local claims select LOCAL workflows; M4.2 remote claims select REMOTE
workflows. Both use the same repository claim transaction, workflow sequence
checks, retry schedule, attempt history, database time, lease, and fencing
semantics. The remote claim transaction additionally locks the active worker
registration, verifies its generation and credential fingerprint, and
intersects persisted handler IDs with an explicitly remote-pure coordinator
registry. It creates the attempt with the registration generation attached.

Each start, renewal, and result checks both registration and step-lease
identity. A successful/failed result transition, event, attempt update, and
bounded result fingerprint receipt commit atomically. Exact duplicate result
submissions return the stored acknowledgment; changed submissions conflict.
This protects state from response-loss retries but does not deduplicate handler
invocation. M4.2 dispatches only pure handlers; effectful handler registration
remains local-only until external-operation intent, evidence, and reconciliation
can be exposed safely through fenced transactions.

### Consequences and tradeoffs
PostgreSQL remains the sole authority and workers need no direct database
credential. Existing local workflows and Python durable client behavior remain
unchanged. Remote workflow selection is explicit at coordinator configuration,
and old rows default to LOCAL. Single-step claims simplify assignment and
worker limits; sequential per-workflow semantics remain unchanged. The worker
and coordinator share compiled trusted code, and capability strings only
describe a worker—the coordinator registry remains the dispatch allowlist.

Remote execution is at-least-once after lease expiry. A stale result cannot
commit, but a handler may have run before the worker crashed. Pure-only
dispatch avoids supported business effects in this milestone; it is not a
sandbox or proof that a handler is pure. A single shared token means every
credential holder is trusted. No Redis, Python worker execution, effectful
remote dispatch, or DAG scheduling is added.

### Verification and milestone impact
M4.2 verifies PostgreSQL claim/result transactions, local/remote mode
exclusivity, handler capability filtering, duplicate-result receipts, worker
crash/lease recovery, stale fencing, coordinator restart, cancellation, and a
Python durable client against a real coordinator and two OS worker processes.
Run ignored process acceptance with `--features test-support` and Python
durable E2E against an isolated loopback PostgreSQL database. Hosted CI remains
unverified until a completed hosted run. M4.3 has since completed locally;
M4.4 is now technically accepted locally, with release security blocked by the
unresolved Chroma advisories; M4.5–M4.6 remain not started.

## ADR-029 — M4.3 Python Workers Reuse the Fenced Worker Protocol (2026-10-24)

### Context
M4.2 already owns the durable workflow state machine, remote claim transaction,
worker registration generation checks, step leases, fencing, retry scheduling,
and duplicate-result receipts. Python agents and optional LangGraph integrations
currently execute in the local SDK; moving scheduling or workflow state into a
Python worker would create a competing authority and bypass those guarantees.
The initial remote protocol also permits only handlers explicitly declared
remote-pure by the coordinator.

### Decision
Implement Python execution as another authenticated `worker-protocol/v1`
runtime, not as a second workflow client or scheduler. Add additive Python
runtime/feature identifiers and require an explicit coordinator-side list of
Python handler IDs that may be dispatched as pure. The coordinator continues
to select eligible work and atomically create attempts; Python workers only
register, heartbeat, claim, renew, invoke locally registered code, and submit
fenced outcomes through the existing APIs. They never connect to PostgreSQL.

Workflow JSON contains a handler identifier and data only. A worker application
is supplied by the trusted operator at process startup and explicitly builds a
Python handler registry. Handler identifiers are namespaced as `python.*`;
only registry entries declared pure are advertised. The coordinator allowlist
is an independent dispatch gate, and a shared bearer token still means every
token holder is trusted. An advertised capability is not an authorization
grant.

The worker runtime provides bounded async execution and a bounded thread pool
for synchronous handlers. LangGraph and LangChain adapters are optional
wrappers around locally constructed trusted graphs/runnables and use
per-attempt execution context. If an adapter uses Agentrix simulated tools,
those are in-memory per-attempt fixtures only: no durable or external effect
is implied. Existing M2 recording/replay remains unchanged and only captures
managed interactions when its established local capture path is explicitly
used; distributed execution does not claim complete recordings or replay of
unmanaged provider/network calls.

### Consequences and tradeoffs
The Rust coordinator remains authoritative and reuse preserves lease fencing,
retry and result-ack semantics. Python callable definitions never cross the
wire, and no task payload can select an import path or execute code. A Python
worker crash may cause pure handler code to run again after lease expiry;
execution is at-least-once. Sync Python code cannot be forcibly stopped safely
when its thread is cancelled. Pure declarations are trusted claims, not a
sandbox or proof of absence of side effects. Effectful Python handlers remain
unavailable until the full remote external-operation intent, evidence, and
reconciliation protocol is implemented.

### Verification and milestone impact
Local M4.3 verification passed: Rust workspace quality checks and 138 tests
(with two process acceptance tests ignored in the default suite), 339 Python
tests, seven Python/PostgreSQL independent-process E2E tests, and two Rust
worker-process acceptance tests. The coordinator-side allowlist and Python
runtime feature reject unapproved registrations without changing M4.2 Rust
worker dispatch. Hosted CI remains unverified until a workflow completes.
M4.4 is now technically accepted locally, with release security blocked by the
unresolved Chroma advisories; M4.5–M4.6 remain not started.
## ADR-030 — M4.4 Managed RAG Reliability Scope (2026-10-24)

### Context
The existing roadmap associated M4.4–M4.6 with authorization, approvals, and
execution budgets. The active milestone request explicitly assigns M4.4 to
RAG reliability and names M4.5 observability and M4.6 release hardening. The
Python SDK already has a registered, recorded retrieval boundary and optional
LangChain/LangGraph adapters, so RAG integrations can extend it without
creating a second runtime.

### Decision
Treat the current explicit request as the source of scope: M4.4 adds optional
Chroma, Qdrant and read-only pgvector adapters, bounded deterministic
retrieval faults, metrics against declared labels, literal answer checks,
versioned evidence comparison reports, and an offline LangGraph sample. Keep
strict replay on the existing managed interaction cursor. Do not implement
authorization, approvals, budgets, or observability as part of this task.

Provider score meanings remain explicit rather than normalized into a false
common metric. For offline ranking, duplicate IDs count at first rank and
unjudged documents are zero gain; no-label queries are unavailable. Answer
checks establish only citation membership and explicit fixture constraints,
not semantic grounding. Distributed Python RAG is allowed only through the
existing trusted pure-handler protocol; it does not add distributed
recording/replay.

### Consequences and limits
Optional vector clients stay out of the core dependency set. Local Chroma and
Qdrant tests need no external service. pgvector verification requires a real,
isolated PostgreSQL instance with the extension. The 2026-10-24 acceptance run
used an ephemeral pgvector container and passed the real database test; the
full distributed worker and regression evidence is recorded in
`docs/M4_RAG_ACCEPTANCE.md`. The previous M4.4 policy/approval backlog is
deferred and must be rescheduled explicitly rather than implied complete.

### Milestone impact
M4.4 technical acceptance is complete locally based on the recorded evidence.
Release remains security-blocked by unresolved Chroma advisories without human
risk acceptance. M4.5 observability and M4.6 release hardening remain not
started; hosted CI is not claimed.

## ADR-031 — Chroma Advisory Release Blocker and CI Exception (2026-10-24)

The locked optional `chromadb==1.5.9` dependency is reported by `uv audit
--locked` with eight records for four distinct advisory IDs, each reporting no
fixed version. OSV records the affected ranges through 1.5.9; PyPI's release
history and the upstream tracking issue show 1.5.9 as the latest release
checked on 2026-10-24. The advisories are:

- `PYSEC-2026-311` / `CVE-2026-45829`, Critical 9.3: pre-authentication
  code injection through collection creation with an untrusted model
  repository and `trust_remote_code=true`.
- `PYSEC-2026-3813` / `CVE-2026-45830`, High 8.8: authenticated cross-tenant
  collection access.
- `PYSEC-2026-3814` / `CVE-2026-45833`, Critical 9.4: code injection through
  collection update with `trust_remote_code=true` and update permission.
- `PYSEC-2026-3815` / `CVE-2026-45831`, High 8.8: SimpleRBAC does not scope
  permissions to tenant/database/collection.

The default adapter uses Chroma's ephemeral local client and does not launch a
Chroma server or set `trust_remote_code`; that reduces exposure for the tested
local path but is not a remediation. The adapter also permits caller-owned
clients, and no exploitability test was performed. Optional packaging tests
that pass do not establish security.

### Decision

Keep Chroma optional and retain the adapter required by M4.4. CI uses
`--ignore-until-fixed` for exactly these four IDs so unrelated dependency
findings still fail the gate. This exception does not mean the audit is clean
and does not approve the risk. Do not expose a Chroma Python server or enable
`trust_remote_code` for untrusted model repositories. Remove the exceptions
when fixed releases exist.

### Consequences

The dependency audit exits 1 and release is blocked until a patched release is
available or a human explicitly accepts a scoped risk. Consumers must
consciously opt into the Chroma extra and evaluate their deployment mode.
Assessment sources checked 2026-10-24: [OSV PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311), [OSV PYSEC-2026-3813](https://osv.dev/vulnerability/PYSEC-2026-3813), [OSV PYSEC-2026-3814](https://osv.dev/vulnerability/PYSEC-2026-3814), [OSV PYSEC-2026-3815](https://osv.dev/vulnerability/PYSEC-2026-3815), [PyPI release history](https://pypi.org/project/chromadb/), and [upstream remediation tracking](https://github.com/chroma-core/chroma/issues/7909).

## ADR-032 — Separate Attempt-Bound Diagnostic Spans from Workflow Events (2026-10-24)

### Status
Accepted for the partial M4.5 implementation; milestone acceptance remains incomplete.

### Context
The coordinator already persists authoritative workflow transitions, step
attempts, leases, retries, and effect evidence. Python and Rust worker
boundaries expose additional operation timing and error-category information,
but diagnostic collection must not become a second source of execution truth.
Distributed attempt artifacts also are not M2 strict-replay recordings.

### Decision
Store bounded, payload-free diagnostic span summaries in a dedicated additive
table and ingest them only through the authenticated worker protocol. Verify
each batch against the active worker generation and exact attempt fencing
identity; verify its stable operation ID against PostgreSQL, persist only a
SHA-256 reference fingerprint, and make exact batch retries idempotent. Build
workflow timelines by merging durable events, attempts, and diagnostic spans
while labeling their provenance. Diagnostic timestamps from buffered worker
batches are database receipt times, not asserted operation timestamps. Failed
diagnostic uploads do not alter execution results.

This decision supersedes only the observability milestone timing in ADR-011:
OpenTelemetry export and Rust query/inspection APIs belong to M4.5; the M5
dashboard consumes accepted M4.5 APIs and is not part of this milestone.

### Consequences and limits
Workflow state remains authoritative and diagnostics can be incomplete or
absent. At the time of this decision, exporter, callback, and retention work
were pending. Their current semantics and remaining evidence gaps are recorded
in ADR-033 and `docs/M4_OBSERVABILITY_ACCEPTANCE.md`. Inspection APIs inherit
the coordinator's loopback-only unauthenticated read boundary. The unresolved
Chroma advisories remain release blockers and are not accepted by this
decision.

### Milestone impact
At this decision's initial implementation stage, M4.5 remained incomplete while
framework, exporter, and retention work was pending. ADR-033 and
`docs/M4_OBSERVABILITY_ACCEPTANCE.md` record the current implementation and
remaining process/performance evidence. M4.6 remains not started.

## ADR-033 — Keep Telemetry Best-Effort and Completeness Scoped (2026-10-24)

### Status
Accepted for the M4.5 implementation; operational acceptance remains incomplete.

### Context
M4.5 adds two observation paths: authenticated attempt-bound summaries stored
in PostgreSQL for SDK/CLI inspection, and optional OpenTelemetry export. Neither
path may become an execution dependency or a competing source of state. A
reported complete trace must not imply arbitrary Python, graph, or network
operations were observed.

### Decision
Keep OTLP disabled by default, use bounded batch queues and export deadlines,
and make flush/export errors diagnostic-only. Attribute allowlists exclude
prompt, completion, retrieved-document, tool-payload, and credential values by
default. Diagnostic completeness is `complete` only when every persisted
attempt has a root summary, all batches reported capture complete, and no
dropped events were reported; `partial` describes incomplete available
evidence and `unavailable` means no diagnostic spans remain. The status is
explicitly scoped to the worker's declared instrumentation. Retention removes
only bounded batches of diagnostic rows. Worker drain/resume is not exposed
until a durable claim-pause state can be versioned and serialized with claims.

### Consequences and limits
Telemetry loss cannot alter workflow outcomes, but an unreachable exporter can
still create operational visibility gaps. `complete` is not a guarantee of
complete application tracing. Timeline diagnostic timestamps are receipt
times unless an occurrence timestamp is verified. There is no performance
baseline yet; full mixed-worker acceptance and a real OTLP outage run remain
required. Chroma dependency advisories remain a separate unaccepted release
security blocker. M4.6 remains not started.

## ADR-034 — Keep M4.6 acceptance evidence scoped to observed failures (2026-10-25)

### Status

Accepted as the M4.6 local evidence and release-gate decision.

### Context

The M4.6 local work added real-process distributed stress profiles, repeated
mixed-worker acceptance, an active-workflow PostgreSQL restart test, focused
security checks, and release-artifact smoke checks. The measured profiles
passed at requested concurrency 10, 50, and 100 and for a 10-minute sustained
run. However, not every requested failure boundary was injected, and one
earlier combined-process run failed a liveness assertion whose exiting process
was not captured. Nine later combined-process runs passed after the assertion
was improved; the initial cause remains unknown.

### Decision

Report the measurements and tested recovery paths as local evidence, but keep
M4.6 technical acceptance open until remaining registration/lease/diagnostic
and database-pressure cases have bounded real-process or database evidence and
the transient process exit is understood. Do not derive missing metrics from
unrelated timestamps. Keep queue-wait duration, result-submission latency,
global workflow rate, OTLP queue/drop counts, and per-process CPU/RSS explicitly
unavailable where their source boundaries are absent.

Keep M4.6 technical acceptance, release-security approval, hosted CI
verification, and production readiness as separate decisions. The locked
Chroma advisories remain an unresolved release-security blocker; clean core and
non-Chroma extras do not make the Chroma feature safe.

### Consequences

The raw profiles and exact limitations are recorded in
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`. Current local evidence does not
claim universal exactly-once execution, complete fault-matrix coverage,
production capacity, hosted CI success, or production readiness. Worker drain
and resume remain deferred until a durable fenced claim-pause mechanism exists.

## ADR-035 — Preserve the M4.6 liveness and release gates after follow-up verification (2026-10-25)

### Status

Accepted as the M4.6.1 evidence record; M4.6 technical acceptance remains open.

### Context

The follow-up added eight real-process fault cases, six PostgreSQL resilience
cases, OTLP shutdown tests, and a diagnostic-label redaction regression. The
full local Rust and Python suites passed against disposable PostgreSQL, and
controlled benchmark variants showed substantial throughput sensitivity to
Python worker count and per-worker concurrency. However, the original
combined-process liveness failure did not retain the failed process identity
or log. Seven later standard combined executions passed, while the requested
constrained-resource and injected-delay campaigns were not completed. The
locked Chroma audit still reports eight findings across four unique IDs and no
fix versions.

### Decision

Record the passing fault, database, telemetry, security-regression, and
performance evidence without treating them as proof that the earlier liveness
failure is fixed. Keep M4.6 technical acceptance open until the liveness
residual risk is supported by sufficient repeat/perturbation evidence or a
reviewed residual-risk decision. Keep release-security approval blocked by the
affected Chroma dependency; no audit exceptions or risk acceptance are added.
Hosted CI verification and production readiness remain separate gates.

Do not infer queue-wait duration from claim timing, result-submission latency
from completion timing, exporter queue/drop counts from receiver counts, or a
platform-wide bottleneck from the current closed-loop benchmark. The measured
worker-capacity sensitivity guides further profiling but does not authorize an
unmeasured scheduler or database optimization.

### Consequences

The updated fault matrix, benchmark figures, shutdown timings, audit status,
and limitations are in `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`. The
synthetic-secret redaction is a narrow long-token-shape heuristic, not general
secret or PII detection. Worker drain/resume remains deferred; no M5 work,
commit, or push is part of this evidence update.

## ADR-036 — Close M4.6 technical acceptance after heartbeat recovery fix (2026-10-25)

### Status

Accepted for local M4.6 technical acceptance. This updates the interim liveness
status in ADR-035; release-security, hosted-CI, and production-readiness gates
remain separate.

### Context

The combined-process failure campaign identified a Python worker whose
registration expired following coordinator restart. A deterministic worker
regression reproduced a sequence gap when a heartbeat request failed before
commit: the runtime had incremented its local sequence before acknowledgment.
A separate regression showed that fatal heartbeat errors could set the stop
event and be missed by the loop's final error check, yielding a clean process
exit. Both defects were fixed and tested. Historic failed-run logs did not
retain the exact heartbeat response code for every occurrence.

### Decision

Keep the last acknowledged heartbeat sequence as the worker's durable retry
position; resend that sequence after transient or ambiguous failures, and
advance only after a valid response. Surface fatal heartbeat errors after the
worker loop exits. Accept M4.6 technically for this local evidence set after
eight real-process fault cases, six PostgreSQL resilience cases, full local
Rust/Python regression, and final liveness campaigns of 30 standard, 10
below-normal-priority, and 10 delayed runs pass. The earlier failed runs remain
recorded as pre-fix evidence rather than removed from the report.

Keep release-security blocked by the four unresolved Chroma advisory IDs. Do
not treat local results as hosted CI verification or production readiness.

### Consequences

Heartbeat retries preserve the same idempotency key until the coordinator
acknowledges the sequence. This uses the existing persisted heartbeat
request/response deduplication and does not alter attempt fencing or workflow
authority. Liveness artifacts and test commands are recorded in
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`; worker drain/resume remains
deferred, and no M5 work is included.

## ADR-037 — M5.1 Local Developer Control Plane (2026-10-25)

### Status

Accepted for local M5.1 technical acceptance. Hosted CI, release security, and
production readiness remain separate gates; M5.2 has not started.

### Context

M4.5 exposes durable workflow, attempt, timeline, trace, explanation, worker,
and diagnostic evidence through Rust APIs. Developers need a usable browser
surface for that evidence without creating another workflow store, exposing
worker credentials, or changing the coordinator's local trust boundary.

### Decision

Build the local console as React/TypeScript/Vite with React Router, TanStack
Query, and Vitest. Use a same-origin `/api` proxy to the existing coordinator,
allow only credential-free loopback targets, bind Vite to loopback, and omit
browser credentials. Keep workflow inspection read-only and PostgreSQL
authoritative. Add only bounded workflow-list, overview, safe worker projection,
and persisted diagnostic activity endpoints. Do not expose raw prompts,
retrieved documents, tool arguments, arbitrary worker metadata, or administrative
worker controls by default.

The timeline must preserve persisted event/attempt times and distinguish them
from diagnostic database receipt times. Trace completeness remains scoped to
instrumented APIs. RAG score cards may show a numeric value only when stored
evidence supports it; the current distributed path does not persist ranking
scores, so they display “Not recorded.”

### Consequences and evidence

The console supports local single-developer inspection only. The underlying
coordinator inspection APIs remain unauthenticated on loopback; this is not a
hosted or multi-user security boundary. Browser acceptance with disposable
PostgreSQL verified workflow listing/detail, mixed LangGraph/LangChain spans,
RAG fault/evaluation evidence, worker projections, failure explanation, and
coordinator outage/recovery. A harness defect that changed the coordinator's
loopback port on restart was found by this test and fixed by preserving the
published port; after recovery, all worker heartbeats resumed and a new durable
Python workflow completed. Full evidence is in
`docs/M5_CONTROL_PLANE_ACCEPTANCE.md`.

M5.1 does not add workflow DAG editing, replay diff, global runtime metrics,
persisted ranking scores, hosted authentication, or production-readiness
claims. The locked Chroma audit remains a release-security blocker; hosted CI
is unverified.

## ADR-038 — M5.2 Dependency Graphs and Local Regression Comparison (2026-10-25)

### Status

Implemented locally; final M5.2 technical acceptance is recorded separately.
This decision does not approve release security, hosted CI, or production
readiness.

### Context

The repository roadmap defines M5.2 as workflow graph/DAG editing, replay
comparison, and persisted run metrics or cost estimates. The existing durable
scheduler is serial, PostgreSQL is authoritative, and M2 strict replay belongs
to the Python SDK. The durable metrics schema does not persist queue eligibility,
result-submission timing, model token usage, or pricing.

### Decision

Extend workflow creation with explicit same-workflow prerequisites. Keep legacy
requests as ordinal chains; require every graph-mode step to include an ID and
dependency list, where an empty list identifies a root. Reject mixed-presence,
invalid references, self/duplicate edges, cycles, and oversized graphs before
writing. Persist graph edges transactionally and backfill existing definitions
as ordinal chains. Dependencies control readiness only: select ready work by
ordinal and retain at most one active step per workflow. Submitted definitions
remain immutable and outputs do not flow implicitly across edges.

Generate a bounded, schema-versioned local regression artifact from the typed
Python SDK result. Import it in the browser as evidence only; do not execute
Python or persist it in PostgreSQL/browser storage. Keep M2 replay results
separate from durable event and trace timelines. Continue to show unavailable
metrics explicitly; do not derive queue-wait, result-submission latency, or
cost from unrelated timestamps, durations, model names, or call counts.

### Consequences

The workflow API remains unauthenticated and safe only under the documented
loopback/local-user trust boundary. The graph inspector projects no input or
output values. The M2 artifact is unsigned and may be edited; strict validation
does not establish provenance or confidential storage. Trusted Python agent
code is not OS-sandboxed and may make direct network calls during replay.
Queue-wait, result-submission latency, and cost remain unavailable. See
`docs/M5_STUDIO_ACCEPTANCE.md` for verified behavior and separate security,
CI, and production-readiness verdicts.

## ADR-039 — M6 Redis hints and separate effect-audit cohort (2026-10-26)

### Status

Local technical acceptance passed on 2026-10-26. Release-security approval
remains blocked by Chroma advisories, hosted CI is unverified, and production
readiness is not assessed.

### Context

M6 requires Redis Streams coordination without moving workflow authority out of
PostgreSQL, plus a 1,000-workflow fault experiment and provider-side duplicate
committed-effect evidence. Existing independent Rust and Python workers claim
through the coordinator's fenced PostgreSQL transactions. Remote Python
handlers are restricted to pure, trusted registrations.

### Decision

Use optional, payload-free Redis Stream wake hints to reduce Rust worker claim
latency. The coordinator publishes after commits that can make work runnable.
Rust workers may wake and then make their existing authenticated HTTP claim;
PostgreSQL alone decides ownership, attempt identity, and fencing. Timed polling
remains active so lost, delayed, duplicate, or unavailable hints do not block
execution. Bound the publisher queue, stream length, read batch/block duration,
command timeout, reconnect delay, and shutdown. Redis content carries no
workflow data or credentials and never authorizes completion. This first
local-only transport accepts loopback `redis://` endpoints; remote Redis/TLS
deployment needs a separate design and verification.

For the benchmark, use a separate local Rust idempotent-effect cohort backed by
an independent simulated provider audit alongside the 1,000-workflow Python
worker load. The provider audit counts commits rather than handler invocations
or PostgreSQL external-operation records. Unsafe effects are reported as
ambiguous where no idempotency or reconciliation proves an outcome. Do not
enable remote effectful Python handlers or describe the cohorts as one workload.

### Consequences

Redis improves wake-up latency only when reachable; it does not replace the
claim poll or provide exactly-once execution. The effect cohort is an explicit
simulated-provider test of supported idempotency semantics, not a claim about
arbitrary external services. The local M6 report records three matched
1,000-workflow profiles, live Redis/process fault evidence, sampled resources,
provider commit counts, and limitations. Security and hosted CI gates remain
separate from local technical acceptance.

The M6.1 follow-up adds test-only correlation between a consumed stream ID and
the claim sequence it wakes, plus a provider fixture that can commit and drop a
configured acknowledgment before an idempotent replay. M6.2 verified these
paths against disposable Redis and PostgreSQL. The publisher's capacity-one
queue drops excess wake hints without blocking; correctness still comes from
PostgreSQL polling and fenced claims. See `docs/M6_DISTRIBUTED_ACCEPTANCE.md`.

## ADR-040 — Local operator authority and durable approval (2026-10-26)

### Status

Authorized for M7 implementation. Technical acceptance and the separate
release-security, hosted-CI, and production-readiness gates are not implied.

### Context

The console is loopback-bound but does not authenticate a human. Loopback is a
network boundary, not approval authority. M7 needs one explicit local operator
identity that can make durable, auditable decisions without changing the
worker trust model or putting a long-lived secret in browser storage.

### Decision

Provision a single local operator credential only through an explicit
coordinator CLI setup/rotation command. Generate a cryptographically random,
high-entropy versioned bearer token and display it once. Never provision on
startup or accept a default/user-chosen token. The PostgreSQL authority record
stores a random credential ID and a domain-separated verifier, never the raw
token. Worker credentials remain distinct. Verification uses fixed-length
constant-time digest comparison. The API derives the audit actor from the
matched credential record and rejects actor/role identity fields supplied by
clients.

The PostgreSQL record is the authority source. If it is absent, malformed, or
unavailable, policy workflow creation and approval decisions fail closed and
protected operations remain undispatchable; ordinary workflows without a
policy retain their existing behavior. Rotation replaces the active verifier
transactionally, immediately invalidating the prior token for future requests.
Historical decisions are immutable and pending requests remain pending.

Operator Bearer credentials are accepted only on explicit operator API routes.
Approval reads and writes are authenticated, bounded, and `no-store`. The
browser accepts the token through a password input and holds it in tab memory
only; it does not persist the token in storage, URLs, cookies, query keys, or
Vite configuration. Decision writes are not automatically retried; after a
lost acknowledgment the client reads PostgreSQL-backed decision state.

Policies are immutable versioned workflow snapshots with exact handler-ID
rules and `ALLOW`, `DENY`, or `REQUIRE_APPROVAL` decisions. They do not evaluate
arbitrary expressions. Missing policy preserves legacy behavior. For a
configured policy, the explicit default applies when no exact rule matches
(with `DENY` as the safe default). Unknown or invalid policy data fails closed.
Approval binds to the persisted workflow, step, stable operation key, handler,
effective input, and policy identity/version/content. PostgreSQL controls
request state and decision/audit transitions. Claims remain blocked until an
approved binding is valid; invocation start rechecks expiry, binding, lease,
registration generation, and fencing. Approval permits an attempt and does
not assert that an external effect committed.

### Limitations and consequences

This is possession-based single-operator local authorization, not hosted
identity, multi-user RBAC, tenant isolation, MFA, or proof of human intent.
Same-account malware, browser XSS/extensions, trusted handler code with direct
network access, privileged OS users, and PostgreSQL administrators are outside
the guarantee. Loopback HTTP remains a local-only limitation; remote access
needs a separate transport and identity design. No universal exactly-once
execution guarantee is made. Release-security, hosted-CI, and production
readiness remain separate gates.

The approval detail view intentionally omits raw workflow input and opaque
fingerprints because the coordinator has no schema-aware redaction contract for
arbitrary handler payloads. Operators must review the trusted workflow
submission/source separately; the UI alone does not explain the business
meaning of every value being authorized.
## ADR-041 — Derive dashboard metrics only from persisted execution evidence (2026-10-26)

### Status

Accepted for the real-metrics dashboard implementation; technical acceptance is
pending reproducible database and browser evidence.

### Context

The redesigned Overview contained URL/build-flag demo mode and synthetic run,
chart, health, and graph details. The existing overview API reports current
workflow status over a creation-time window, which cannot safely be presented
as terminal activity or latency. The schema has durable timestamps, attempt
records, dependency edges, approval state, worker leases, and diagnostic spans,
but some historical observations (notably worker capacity samples) do not
exist.

### Decision

Remove demo-selected dashboard behavior and derive each displayed value from
bounded coordinator queries over its authoritative persisted source. Use one
PostgreSQL as_of and selected window per aggregate response. Define
denominators, units, timestamps, filters, sample counts, percentile minimums,
and empty/unavailable behavior in docs/REAL_METRICS_ACCEPTANCE.md. Report
unknown or unsupported evidence as unknown/unavailable; do not infer failure
categories from free-form messages or synthesize history from current state.
Keep simulation, deterministic providers, test fixtures, and offline replay as
separate capabilities. Keep PostgreSQL as the execution authority and Redis as
optional wake hints. Do not add an aggregate cache without measured need.

### Consequences and limits

Current status, terminal activity, and creation totals remain distinct
measurements. Partial diagnostic data can classify only the failures it
records. Historical worker utilization remains unavailable until real samples
are durably stored. Dashboard rows link to persisted run evidence and never
include raw workflow payloads. Empty data and failed requests must be visually
distinct. Release security, hosted CI, and production readiness remain separate
gates.

## ADR-042 — Version observed provider model metadata (2026-10-27)

### Status

Accepted for the managed OpenAI provider contract hardening.

### Context

The managed request already records the caller-selected model, and the boundary
records the provider alias and measured duration. OpenAI can return a different
model identifier and can attach request IDs to failed status responses. The
current `ModelResponse` and recording error contracts cannot preserve all of
that evidence, while strict replay rejects unknown response fields.

### Decision

Add optional `provider_model_id` to `ModelResponse` and optional
`provider_request_id` to safe model errors and their recording details. Use
recording schema v4 when a managed model response captures the provider-selected
model ID or a failed model interaction captures a provider request ID. Keep the
reader compatible with schemas v1–v4. Continue to fail closed for unavailable or
redacted response data and never infer absent provider metadata.

### Consequences and limits

Current Agentrix versions continue to read v1–v3 artifacts. Earlier versions
that only understand v1–v3 will reject v4 artifacts until upgraded. Provider
model and request IDs are attribution metadata, not proof of model identity or
request authenticity. Token usage and duration remain separately attributed to
the returned response and measured managed boundary.

## ADR-043 — Keep AI Studio operations local and explicitly gated (2026-10-27)

### Status

Accepted for the AI capability and developer-experience expansion.

### Context

The console needs a supported way to run registered scenarios, inspect provider
configuration, evaluate bounded RAG data, compare registered models, and request
an optional semantic groundedness judgment. The Rust coordinator does not own
these Python SDK operations, and its PostgreSQL store remains authoritative for
durable workflow state.

### Decision

Expose only typed, bounded Python Studio routes behind the loopback Vite proxy.
Provider calls require the server-side live-call gate and registered provider/model
identities. The provider test uses a fixed prompt and one-token limit; local model
adapters verify installation before generating. A groundedness request is explicit,
bounded to 16 evidence documents and 48 KiB of query/answer/evidence, and uses the
existing versioned rubric. Its stored artifact contains score, label, observed usage,
and provenance only; it never stores the query, candidate answer, evidence content,
or raw judge response. Deterministic RAG metrics remain separate from fallible model
judgments. No AI Studio operation changes M7 policy or approval semantics.

### Consequences and limits

The optional Python server is a second local process and remains an unauthenticated
local-user development boundary, not a multi-user or production service. Enabling
live calls can send user-supplied data to a provider and incur charges. A groundedness
score is a model judgment, not objective ground truth. Provider metadata and local
artifacts do not imply that live network services are configured or available.

## ADR-044 — Keep RAG judge requests provider-neutral (2026-10-27)

### Status

Accepted for multi-provider RAG evaluation.

### Context

The RAG judge previously sent `temperature=0` on every provider request. Gemini 3
rejects temperature and top-p controls, and the current Anthropic Messages API
version rejects its sampling controls. This made the shared judge unusable with
otherwise supported model configurations.

### Decision

Keep the judge's bounded 64-token output limit and omit optional sampling
controls from its provider-neutral request. Provider adapters may apply only
controls supported by their declared contract; the evaluator does not infer
capabilities from model names.

### Consequences and limits

Provider defaults may produce different judgments across repeated calls. The
judge remains fallible and non-ground-truth, with provider/model and usage
provenance; deterministic retrieval metrics and citation checks remain separate.
No repeatability or objective-groundedness claim is made for the model judgment.

## ADR-045 — Remove vulnerable optional Chroma support (2026-10-28)

Accepted for release hardening; supersedes ADR-031's decision to retain Chroma.
The locked Chroma release has four unpatched advisories. Retaining its extra
would keep vulnerable code in supported installations even though the intended
local ephemeral client does not run the affected server paths. Remove the
`chroma` extra and Chroma from `rag`, regenerate the lock, and retain an importable
compatibility class that fails before importing or invoking Chroma. Callers must
export their collections and reindex using Qdrant or pgvector; this is an explicit
optional-integration compatibility break justified by dependency security.
No advisory suppression or automatic data migration is introduced. The fresh
Python lock audit is clean; the separate inactive Rust RSA lockfile advisory
remains unresolved. Evidence: [release security findings](RELEASE_SECURITY_FINDINGS.md).

## ADR-046 — Enforce the coordinator's browser-local boundary (2026-10-28)

RC1 reproduced untrusted HTTP Host acceptance and cross-site body-free POST
cancellation reachability. Binding to loopback alone does not prevent browser
DNS rebinding or cross-site mutation attempts. Validate every supplied Host and
absolute-URI authority as a loopback IP or localhost, rejecting duplicates,
userinfo and malformed ports. On POST/PUT/PATCH/DELETE, reject duplicate,
opaque or nonlocal browser Origin values before route handlers. Permit local
HTTP(S) origins, including Vite's proxy port. Omitted Host supports HTTP/1.0 and
in-process clients; omitted Origin preserves nonbrowser local SDK/worker/CLI
requests. These are request-boundary checks, not user authentication or a claim
of sandboxing; local processes remain trusted. M7 credential, policy, lease,
fencing and effect semantics are unchanged. Tests cover hostile requests and
existing local behavior; the real M7/browser run verifies proxy compatibility.

## ADR-047 — Select Bedrock authentication without fallback (2026-10-29)

Keep one Bedrock provider and one small shared SDK-auth helper for generation
and embeddings. Explicit api_key uses the SDK bearer signer; iam supplies the
environment IAM pair/session token to the SDK; aws_profile retains the normal
profile/SSO/role chain with SigV4. Absent mode preserves legacy SDK selection.
Do not infer API-key lifetime, mutate the process environment, sign requests
manually, or change authentication after an AWS failure. Isolate only explicit
API-key/IAM client sessions from unrelated profile selection. Bearer sessions
use an empty SDK IAM credential resolver to avoid unrelated credential-process
or metadata requests; the SDK's bearer token resolver/signing remains in use.
This depends on tested botocore session components and needs regression when
upgrading the AWS SDK. No new AWS credentials are fabricated for bearer mode.

The console remains read-only and reports only an authentication enum and
presence hints. SDK service/operation metadata gates bearer availability
checks; unsupported operations return an actionable error rather than using IAM
behind the user's back. Model invocation, expiry validity, entitlements and runtime
connectivity remain unverified until separately authorized live acceptance.

## ADR-048 — Persist Groq admission state outside worker memory (2026-10-29)

Use a transaction-locked SQLite ledger in the local `.agentrix` state directory
for Groq request/token reservations, cooldowns, observed usage, outcomes and
latency. All local workers sharing a Groq account/model must use the same
database path; `AGENTRIX_GROQ_ACCOUNT_ID` provides a stable non-secret identity
when credentials rotate. A credential-derived hash is the default identity.
Redis is not required, and counters remain explicitly local estimates rather
than a provider quota balance. Groq GPT-OSS-120B calls use the lower Campaign C
budgets, reserve prompt plus maximum output tokens before admission, and retain
the reservation if token usage is unavailable. Retries stay disabled unless
explicitly configured and pass through admission again.

This keeps M10 usable without a new mandatory database dependency and shares
state atomically across processes on one host. SQLite is not a multi-host
coordination database: deployments whose workers run on separate hosts must
provide one shared transactional limiter store before enabling Groq there. No
fallback to process-local counters is allowed as proof of aggregate quotas.
Provider headers/errors can tighten local cooldowns, but local counters never
claim exact provider-side remaining quota.

## ADR-049 — Persist local Evaluation Lab evidence with explicit unknown outcomes (2026-11-03)

### Status

Accepted architecture for M11.7; implementation and acceptance remain pending.
See [M11.7 acceptance](M11_7_EVALUATION_AND_JUDGE_ACCEPTANCE.md).

### Decision

Keep dataset evaluation and configurable model judging in the trusted local
Python Studio service, using owner-scoped PostgreSQL records and the existing
coordinator operator-session authority. These evaluation jobs are distinct from
Rust durable workflow runs. Use immutable dataset and rubric revisions; pin
generation and judge configuration to those revisions. Canonical dataset
fingerprints identify input snapshots and make no quality claim.

Persist an invocation claim before calling a registered model binding. A timeout
or process interruption after invocation cannot prove that a remote effect did
not occur. Preserve the attempt as `OUTCOME_UNKNOWN`; resume only unclaimed
work, and require an explicit replacement decision before repeating ambiguous
work. Preserve prior observations rather than overwriting their history. No
exactly-once provider-call guarantee is implied.

Explicit cancellation persists the parent job's `CANCELLED` state before
cancelling local tasks. This parent state fences new case claims. Never-claimed
cases remain `QUEUED`, meaning pending work that is not authorized to execute
until explicit resume. Claimed calls interrupted by cancellation become
`OUTCOME_UNKNOWN`. Explicit resume may reactivate a cancelled or interrupted
job only when unclaimed cases remain, and executes only those queued cases;
it leaves unknown attempts untouched. A completed resume still reports an
unknown outcome if an earlier ambiguous case remains unresolved.

Keep deterministic measurements separate from fallible judge assessments.
Normalize configurable criterion ranges before combining weights, retain invalid
responses in validity denominators, and record original answer positions in
reversed pairwise comparisons. A position-sensitive outcome is an observation,
not a general claim of provider bias. RAG evaluation links the original persisted
owner-scoped evidence; missing relevance labels or verified price evidence
remains unavailable rather than synthesized.

Repeated-judge validity uses all requested observations as its denominator;
score summaries use only valid observations. Population variance and standard
deviation describe those observed scores. Score agreement is the fraction of
valid observation pairs with equal normalized weighted scores; pass stability
is the larger of the passing and failing valid counts divided by the valid
count. A single valid observation has agreement and stability of one, without
establishing repeatability; no valid observations yields unavailable summaries.
Balanced pairwise checks retain each AB and BA response and its original
position, mapped preference, validity, and error evidence. Rubric identity and
version remain part of the persisted pairwise configuration.

Judge requests use provider-neutral generation defaults, following ADR-044.
The prompt carries the configured evidence policy and supported response
schema, while server-side validation remains authoritative. Evidence is
optional when the policy disables its requirement, rather than forbidden.

Optional user-provided relevant chunk IDs are pinned in RAG judge configuration
as relevance labels with explicit provenance. Precision and recall compare those
labels with the original persisted retrieved chunk IDs; they do not perform a
new retrieval. Missing labels or an undefined denominator remains unavailable.
Configured quality criterion scores remain labelled model assessments, and a
criterion score never becomes a fabricated count of unsupported claims.

### Consequences and limits

The local Studio process owns execution and restart classification; PostgreSQL
owns persisted evidence. This does not introduce a multi-host evaluation worker
protocol or change coordinator lease, approval, or external-effect semantics.
Provider execution remains explicitly gated, and local deterministic fixtures
must be deliberately configured and labelled. They verify plumbing and cannot
establish live-provider quality. Acceptance requires isolated database tests,
actual browser workflows, and restart evidence before a completion claim.

## M11.8 — Scoped security campaign boundaries

The initial Security Lab persists owner-scoped immutable cases, policies and
campaign attempts in PostgreSQL. Its Studio campaign target is the existing
persistent RAG path; policy checks run before retrieval, before model use of
retrieved context, and before an answer is returned. Existing M7 tool-loop
checks are optional hooks, not a Studio tool executor. The coordinator's pure
remote-handler contract cannot safely stand in for a durable authorized tool
effect, so that target remains unavailable pending a real approval and effect
protocol. Unknown external outcomes are retained without automatic retry.

Literal indicators and fixed redaction patterns provide reproducible local
checks, not comprehensive injection detection or PII protection. Unrecognized
sensitive values can remain in stored text. Controlled fixtures and narrowly
stated evidence are required; see M11_8_LLM_SECURITY_ACCEPTANCE.md for the
partial acceptance and outstanding work.
