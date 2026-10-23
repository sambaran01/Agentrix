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
        Worker[Future Python workers - not part of M3.5]
    end
    Scheduler <-->|Versioned HTTP/JSON - later M3| Worker
    Scheduler <-.->|Wake-up and delivery hints only - M6| Redis[(Redis Streams)]

    subgraph Observability[Observability plane - M5]
        Telemetry[OpenTelemetry traces and metrics]
        Dashboard[React and TypeScript developer dashboard]
    end
    Scheduler --> Telemetry
    Worker --> Telemetry
    Dashboard -->|Read-only query APIs| API
```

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
- **Execution plane (Python):** Python SDK/agent adapters own AI-agent execution, tools, and model integrations. A versioned Python worker protocol is a later M3 phase; M3.3 currently runs only registered in-process Rust step handlers. Workers do not own scheduling truth.
- **Service boundary:** coordinator and workers communicate over a versioned HTTP/JSON protocol. Tonic/Prost is an optional future RPC choice only if measured needs justify it. Do not migrate the Python SDK or add PyO3/native bindings as part of this architecture decision.
- **Persistence plane (PostgreSQL):** authoritative workflows, step states, leases, action records, event ordering, checkpoints, and audit. Rust uses transactional SQLx operations; recovery derives from committed database state.
- **Coordination plane (Redis Streams, M6):** wake-up/delivery hints for distributed workers, never authoritative state. Every delivery must be reconciled against PostgreSQL state and fencing.
- **Observability plane (M5):** Rust and Python emit OpenTelemetry signals; React/TypeScript dashboard reads actual run/workflow data through Rust query APIs. Telemetry and UI are not workflow truth.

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
authoritative; Python callables are not sent to or executed by Rust. Python
worker dispatch, checkpoints, DAG scheduling, and distributed coordination
remain future work. The Python local-run, recording, replay, and regression
paths remain separate.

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
