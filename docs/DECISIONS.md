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
M1/M2 remain Python-first with Python-only current CI. M3 introduces the Rust/Tokio/Axum/SQLx coordinator, PostgreSQL persistence, and Python workers over HTTP/JSON. M4 adds Rust-backed permission and approval enforcement; M5 adds Rust query APIs, OpenTelemetry, and the React/TypeScript dashboard; M6 adds Redis Streams coordination and horizontal workers. Milestone status and exit criteria are otherwise unchanged.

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
