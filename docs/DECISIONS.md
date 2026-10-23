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
