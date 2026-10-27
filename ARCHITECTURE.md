# Architecture

## Architectural stance
M1–M2 are a **Python-first local testing and replay system**. Starting in M3, Rust owns the durable control plane and backend APIs; Python remains the SDK, agent integration, simulation, and worker execution language. PostgreSQL is the durable source of truth. Redis Streams is introduced in M6 for coordination only. Rust services do not become an M1/M2 prerequisite.

```mermaid
flowchart TD
    Dev[Developer] --> SDK[Python SDK and CLI]
    SDK --> Local[Scenario validation, local testing, simulation, evaluation - M1]
    Local --> Recording[Python managed-tool recording - M2.1]
    Recording --> Replay[Strict replay - M2.2]
    Replay --> Regression[Strict replay-based regression - M2.3]
    SDK --> LangGraph[Optional LangGraph adapter - M2.4]
    LangGraph -->|Managed tools only| Local
    SDK -->|Durable v1 HTTP/JSON client - M3.5| API

    subgraph Control[Control plane - Rust, M3]
        API[Axum health/version, workflow, results and resolution API - M3.1-M3.5]
        Scheduler[Tokio scheduler, retries, bounded workers and lease manager - M3.3-M3.4]
        Handlers[Registered Rust handlers and reconciliation callbacks - M3.3-M3.4]
        API <--> Scheduler
        Scheduler --> Handlers
    end
    API <--> PG[(PostgreSQL authoritative state - M3.2)]
    Scheduler <--> PG

    subgraph Execution[Execution plane - Python]
        Worker[Trusted Python worker - pure handlers, M4.3]
        RustWorker[Remote Rust worker - pure handlers, M4.2]
    end
    API <-->|Authenticated worker-protocol/v1 + python_execution_v1| Worker
    API <-->|Authenticated worker-protocol/v1 + task_execution_v1| RustWorker
    Scheduler <-.->|Wake-up and delivery hints only - M6| Redis[(Redis Streams)]

    subgraph Observability[Observability plane - M4.5]
        Telemetry[Attempt-bound diagnostic summaries - partial]
        Dashboard[Loopback React and TypeScript developer console - M5.1-M5.2]
    end
    Scheduler --> Telemetry
    Worker --> Telemetry
    Dashboard -->|Inspection and immutable graph creation APIs - M5.1-M5.2| API
    Regression -->|User-selected local comparison artifact| Dashboard
```

## M5.2 developer studio

M5.2 extends the loopback console with immutable durable-workflow graph
authoring and a local M2 regression-artifact viewer. PostgreSQL remains the
authority for durable workflow definitions, dependency edges, execution state,
and metrics. The Python SDK remains the authority for strict local recording,
replay, and regression. The browser only imports a bounded, versioned,
value-free regression result file; it does not execute Python or send the file
to the coordinator.

Workflow dependencies determine readiness, but execution remains serial with a
stable ordinal tie-break and at most one active step per workflow. A submitted
workflow is immutable. Existing workflows are backfilled as ordinal chains so
their prior execution order remains unchanged. The M2 replay comparison stays
separate from PostgreSQL workflow events and distributed trace spans. Metrics
remain per-workflow aggregates over persisted attempts and retained spans;
queue-wait, result-submission latency, and cost remain unavailable where their
source evidence is not persisted.

## M1 target data flow
M1.6 implements the local SDK path: it invokes registered callables through explicit in-memory simulated tools, applies per-run fault rules and invocation limits, evaluates assertions against actual state/effect evidence, and writes a redacted versioned JSON report. M1.7 exposes this path through `agentrix test` and `agentrix report`, with installed-agent entry points and offline refund demonstrations.

1. CLI loads YAML with size limits and strict schema validation.
2. Agent registry resolves a callable/async callable.
3. Runner creates a fresh simulator state for every run.
4. Agent calls explicitly registered tool handlers; simulator records invocations, attempts, commits, and responses.
5. Runner applies scenario faults, then evaluates assertions against committed effects and final state.
6. Runner writes an atomic, versioned JSON report to `.agentrix/runs/<run-id>/`.
7. CLI emits summary and machine-readable exit status.

**Boundary:** Agentrix can only intercept calls made through its registered tool boundary. An agent that independently calls the network is not fully simulated; the adapter must disclose this limitation.

## M2 recording and replay path
M2.1 captures versioned input and managed-tool interaction evidence at the
registered boundary. M2.2 runs the recorded agent with a replay-only tool
boundary that consumes the ordered capture and returns captured responses or
structured errors. It does not construct a simulator, call registered handlers,
recommit historical effects, reconstruct final state, or reevaluate assertions.
Unavailable/redacted data and mismatches fail explicitly. Replay does not sandbox
agent Python or prevent direct network calls outside the managed boundary.

M2.5 extends this same path with explicit provider-neutral model and retrieval
boundaries attached to each run's `ExecutionContext`. Model inference and
retrieval observations do not create business effects. Model/retrieval calls use
the same capture sequence, per-run fault schedule, invocation limits, schema
validation, strict replay cursor, and regression engine; they do not add a
parallel simulator or artifact format. Recording schema v2 distinguishes
`tool/call`, `model/generate`, and `retriever/search` while preserving the v1
reader. Direct calls outside these boundaries remain invisible and replay is
not network isolation.

## M3 control and execution planes
- **Control plane (Rust):** stable Rust with Tokio for bounded asynchronous orchestration and scheduling; Axum for backend APIs; Tower/tower-http middleware; SQLx for PostgreSQL access and migrations; Serde/serde_json for versioned wire and stored formats. It owns workflow lifecycle/transitions, task dispatch, worker leases and fencing, retry/backoff, checkpoint persistence, crash recovery/resumption, cancellation/timeouts, durable action records and idempotency coordination, permissions/approval enforcement as M4 arrives, event persistence, and operational APIs.
- **Execution plane:** Python owns AI-agent execution and integrations. M3 executes registered Rust handlers in-process; M4.2 adds remote Rust handlers, and M4.3 adds explicitly registered pure Python handlers in a separate worker process. LangChain and LangGraph remain optional Python orchestration adapters. Neither worker runtime accepts executable code from workflow JSON.
- **Service boundary:** coordinator and workers communicate over versioned HTTP/JSON (`worker-protocol/v1`, with additive `task_execution_v1` and `python_execution_v1` negotiation). Workers do not connect directly to PostgreSQL. Tonic/Prost is an optional future RPC choice only if measured needs justify it. Do not migrate the Python SDK or add PyO3/native bindings as part of this architecture decision.
- **Persistence plane (PostgreSQL):** authoritative workflows, step states, leases, action records, event ordering, checkpoints, and audit. Rust uses transactional SQLx operations; recovery derives from committed database state.
- **Coordination plane (Redis Streams, M6):** optional payload-free wake-up hints for Rust workers, never authoritative state. The local implementation accepts loopback `redis://` only, coalesces the publisher queue, bounds stream length and entry count per read, and retains periodic HTTP claims. The read count does not bound total bytes supplied by another Redis writer; acceptance assumes an isolated Redis instance with trusted write access. Every hint is reconciled through PostgreSQL claim state and fencing; remote Redis/TLS is unsupported.
- **M6 acceptance:** locally technically accepted on 2026-10-26 using real Redis/PostgreSQL processes and matched 1,000-workflow profiles. The report retains sampled-resource, recovery-latency, hosted-CI, and Chroma security limitations in `docs/M6_DISTRIBUTED_ACCEPTANCE.md`.
- **Observability plane (M4.5):** PostgreSQL workflow events/attempts remain authoritative; separate attempt-bound diagnostic summaries feed loopback inspection APIs. Optional OpenTelemetry SDK/exporters provide best-effort export and never participate in state transitions. Telemetry cannot mutate workflow state.

M3.1 establishes the Cargo workspace, typed shared identifiers, and an Axum
service with configuration, health/version routes, tracing, and bounded
graceful shutdown. M3.2 adds explicit PostgreSQL persistence mode, transactional
workflow/step state transitions, append-only events, and create/read APIs. M3.3
adds an explicitly enabled sequential executor: bounded Tokio workers claim
registered Rust handlers through PostgreSQL leases and fenced transactions.
Stateless and metadata-only modes remain available. Execution readiness checks
PostgreSQL and local worker-pool availability. M3.4 adds durable bounded retry
schedules, stable per-step operation identities, external-operation outcomes,
query-only reconciliation, and version-checked manual resolution. M3.5 adds an
optional async Python client over the existing versioned HTTP/JSON
boundary and a read-only persisted-results route. Rust/PostgreSQL remains
authoritative; Python callables are not sent to or executed by Rust. M4.1
introduces authenticated registration, capability metadata, heartbeat leases,
and expiry for independent Rust worker processes. M4.2 adds opt-in remote
claiming and execution of coordinator-approved pure Rust handlers, using the
same PostgreSQL attempts, fencing, and retry state as local execution. Remote
external-effect handlers remain disabled until their safety protocol is
available. M4.3 reuses those same authenticated claim, lease, and result routes
for operator-registered pure Python handlers, including optional LangGraph and
LangChain adapters. The coordinator allowlists Python handler IDs separately;
workers execute locally constructed code and never access PostgreSQL. Python
worker invocation is at-least-once after lease expiry, and no remote external
effect protocol is provided. DAG scheduling remains future work. The Python
local-run, recording, replay, and regression paths remain separate from durable
distributed runs.

```mermaid
flowchart LR
    SDK[Python SDK] -->|workflow v1 HTTP/JSON| C[Rust Coordinator / Axum]
    C -->|SQLx transactions| PG[(PostgreSQL authoritative state)]
    W1[Rust Worker A: register, claim, heartbeat, execute, submit] <-->|authenticated worker-protocol/v1 + task_execution_v1| C
    W2[Rust Worker B: register, claim, heartbeat, execute, submit] <-->|authenticated worker-protocol/v1 + task_execution_v1| C
    C -->|M3.3 in-process execution| H[Registered Rust handlers]
    W1 -->|compiled pure handlers only| H
    W2 -->|compiled pure handlers only| H
```

M4.1 worker-registration leases and lifecycle events are stored in PostgreSQL
and are separate from M3 step-attempt leases and fencing tokens. The
coordinator expiration scanner uses database time and persists expiry; an
expired registration means only that its heartbeat lease elapsed, not proof
that the worker process died. Worker capabilities are metadata only and do not
authorize or dispatch task execution.

In M4.2, a remote claim locks the active worker registration and an eligible
REMOTE workflow/step in one PostgreSQL transaction. It requires an unexpired
registration lease, negotiated execution feature, advertised handler ID, and
coordinator-side remote-pure allowlist membership. An attempt stores the
registration generation and execution fencing token. Every start, step
heartbeat, and result operation checks both identities and both leases. Local
and remote claim queries partition on persisted workflow execution mode, so
they cannot claim the same workflow. A result receipt and state/event commit
are atomic; exact repeat submissions return the original acknowledgment, while
conflicting repeats fail.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING
    PENDING --> CANCELLED
    RUNNING --> COMPLETED
    RUNNING --> FAILED
    RUNNING --> CANCELLED
    RUNNING --> NEEDS_ATTENTION
    NEEDS_ATTENTION --> RUNNING
    NEEDS_ATTENTION --> COMPLETED
    NEEDS_ATTENTION --> FAILED
    NEEDS_ATTENTION --> CANCELLED
    COMPLETED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

Persisted M3 workflow transitions are defined in `docs/EXECUTION_MODEL.md`; terminal states are immutable. Step attempts separately record RUNNING, SUCCEEDED, FAILED, ABANDONED, CANCELLED, TIMED_OUT, or AMBIGUOUS. Retry safety is cooperative: unknown external outcomes block rather than imply failure, and Agentrix does not guarantee exactly-once provider effects.

The step lifecycle separately includes retry waiting:

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING
    RUNNING --> RETRY_WAIT
    RETRY_WAIT --> RUNNING
    RUNNING --> NEEDS_ATTENTION
    RETRY_WAIT --> NEEDS_ATTENTION
    NEEDS_ATTENTION --> RETRY_WAIT
    NEEDS_ATTENTION --> COMPLETED
    PENDING --> CANCELLED
    RUNNING --> CANCELLED
    RETRY_WAIT --> CANCELLED
    NEEDS_ATTENTION --> CANCELLED
    RUNNING --> COMPLETED
    RUNNING --> FAILED
    RETRY_WAIT --> FAILED
    NEEDS_ATTENTION --> FAILED
```

## Failure boundaries
- Worker crash before invocation marker: record `NOT_INVOKED`; lease recovery still consumes bounded attempt budget.
- Crash after effect but before acknowledgment: external outcome is **ambiguous**. Retry only under a declared safe contract, reconcile by querying the provider, or pause for explicit versioned resolution.
- Coordinator crash: recover persisted state and expired leases from PostgreSQL.
- Replay missing capture: fail closed rather than call a live service.
- Tool timeout after commit: committed effect remains in simulated state.

## Contracts and evolution
`docs/SCENARIO_SPEC.md` defines scenario v1; `docs/EXECUTION_MODEL.md` defines events and transitions; `docs/API_DESIGN.md` defines public surfaces. Version serialized contracts and record decisions before breaking changes.

## Non-goals
No generic drag-and-drop agent builder, no training foundation models, no built-in vector database, no promise of deterministic fresh LLM calls or universal exactly-once delivery.

## M3 local release-readiness status
M3.6 adds focused process-termination recovery coverage, Python-to-Rust-to-PostgreSQL acceptance, clean wheel installation checks, and a local PostgreSQL latency baseline. These results support continued local M4 development, not production deployment. PostgreSQL is still authoritative; registered Rust handlers are trusted code and may execute more than once after ambiguous failures. Hosted CI is pending. See [M3 release readiness](docs/M3_RELEASE_READINESS.md) for measured evidence, tested crash boundaries, security findings, and unresolved release gates.
## M4.4 RAG reliability boundary
The Python SDK adds optional read-only Chroma, Qdrant, and pgvector retrieval
adapters behind the existing managed retrieval boundary. Agentrix validates
and bounds requests and responses, applies run-local deterministic retrieval
faults, and uses the existing recorder/replay boundary. Strict offline replay
consumes captured retrieval and never calls an adapter. The vector store is
not coordinator state and is not used for workflow durability. The pgvector
adapter validates and quotes its configured relation identifier and
parameterizes query values; it does not own coordinator tables.

RAG ranking and answer checks use explicit fixture judgments and literal
evidence. They do not establish semantic faithfulness. Distributed Python RAG
is supported only as a locally registered pure handler using local fixtures;
M4.3 distributed attempts do not produce M2 recording/replay artifacts, and
unmanaged network access is not intercepted.

### M4.5 observability boundary (locally accepted)

The implementation adds an additive PostgreSQL table for bounded, attempt-bound
diagnostic summaries and loopback timeline/trace/metrics/explanation and worker
inspection APIs. Workflow events, attempts, leases, and effect evidence remain
authoritative. Optional OpenTelemetry export is best-effort; worker diagnostic
summaries remain a separate, authenticated persistence path. Graph and chain
callbacks cover instrumented framework events, not arbitrary unmanaged work.
Retention deletes only expired diagnostic spans in bounded batches. Buffered
diagnostics use database receipt timestamps rather than fabricated occurrence
times. These records do not make distributed attempts M2-replayable. M4.5
technical acceptance passed locally; see `docs/M4_OBSERVABILITY_ACCEPTANCE.md`.

### M4.6 reliability evidence boundary (locally accepted)

Local load profiles used a disposable PostgreSQL/pgvector instance and one
coordinator with two Rust and two Python worker processes. The profiles passed
at requested concurrency 10, 50, and 100, and during a 10-minute sustained
run. They are workload-specific measurements, not a supported capacity claim.
Handler-crash reclaim, coordinator restart, duplicate result acknowledgment,
cancellation, OTLP outage, and PostgreSQL restart recovery have process-level
evidence. M4.6 technical acceptance passed locally; see
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md` for the verified scope and
remaining gaps. Release security, hosted CI, and production readiness are
separate gates.

### M5.1 local control-plane boundary

The developer console is a standalone React/TypeScript/Vite application. It
uses TanStack Query for bounded polling and React Router for shareable workflow
and worker detail URLs. Browser requests use a same-origin `/api` proxy to the
Rust coordinator; the proxy accepts only credential-free loopback targets and
the browser client omits credentials. The dashboard is read-only and has no
worker administration, SQL access, or second workflow database. PostgreSQL
remains authoritative.

Workflow listing and overview data use bounded Rust queries. The console worker
API is a safe projection separate from worker-protocol inspection and omits
arbitrary worker metadata. RAG pages use persisted diagnostic spans; ranking
scores are shown as unavailable because distributed evaluation scores are not
persisted by the current execution path. Timeline rows preserve authoritative
event/attempt ordering and separate those timestamps from diagnostic receipt
times. Trace completeness remains scoped to instrumented spans; it is not a
complete record of unmanaged work.

The web app binds to loopback by default. The coordinator's inspection routes
remain unauthenticated within the existing local-user trust boundary; the
console is not a multi-user or hosted deployment. M5.1 is technically accepted
locally. The Chroma release-security blocker, hosted CI verification, and
production-readiness decision remain separate.

### Optional local AI Studio API

An optional Python Studio API serves local scenario simulation, deterministic
RAG evaluation, model comparison, and explicit model-judge operations to the
console through a separate loopback proxy. Python owns these operations and
their versioned local artifacts; PostgreSQL remains the sole durable workflow
store. Live provider calls require server-side opt-in, and groundedness artifacts
omit the submitted query, answer, evidence text, and raw judge response. This
local development API is not an authenticated service or a sandbox for installed
agent code.


### M7 local policy and approval boundary

M7 adds immutable schema-v1 policy data to opt-in workflow definitions. A policy contains an explicit default and bounded exact-handler rules for `ALLOW`, `DENY`, or `REQUIRE_APPROVAL`; it is data-only and has no expression evaluator. The Rust coordinator validates the policy before PostgreSQL commit and resolves it from persisted handler/input data at claim and handler-start boundaries. No-policy workflows retain their legacy path.

PostgreSQL owns the singleton local operator verifier, approval bindings, decisions, append-only approval transition history, and per-attempt authorization receipts. A protected step with no valid approved request stays in `WAITING_APPROVAL` without an active lease or handler attempt. A durable approval binds the workflow, step, stable operation key, handler, effective persisted input, and canonical policy identity/fingerprint. The handler-start transaction rechecks the current operation binding and fencing lease, then records the authorization receipt before the worker invokes code. Stale claims cannot pass lease/fence validation; stale approvals cannot match changed input.

The console authenticates to operator-only approval APIs with a local bearer credential provisioned separately from worker credentials. The credential is shown once by the explicit setup command, stored in browser memory only, and never injected by the Vite proxy. PostgreSQL remains authoritative through coordinator and worker restarts. This is a single-operator local trust model, not hosted identity, multi-user RBAC, tenant isolation, or an OS sandbox. Approval does not assert that dispatch, completion, or an external effect occurred. M7 evidence is separate from release-security, hosted-CI, and production-readiness gates.
### Real operational dashboard

The existing console remains a read-only React/TypeScript client of the Rust
coordinator. PostgreSQL remains authoritative for workflow, attempt, event,
approval, and worker state. Bounded aggregate endpoints use one database
as_of per selected window; terminal activity is grouped by completion time.
TanStack Query uses shared low-frequency refreshes for expensive aggregates
and keeps health polling separate. Redis remains an optional wake optimization;
PostgreSQL polling stays authoritative. Empty query results, missing
observations, partial diagnostic evidence, and an unavailable backend are
separate UI states. Dashboard data never comes from URL/build-flag demo mode or
a synthetic fallback. Current worker capacity is a snapshot; historical
utilization is unavailable until real durable samples exist. The exact metric
contract is in docs/REAL_METRICS_ACCEPTANCE.md.
