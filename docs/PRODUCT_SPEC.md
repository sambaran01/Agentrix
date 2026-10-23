# Product specification

## Problem
Agent behavior crosses probabilistic LLM decisions and deterministic external side effects. Existing unit tests rarely exercise ambiguous commits, retries, retrieval degradation, approval waits, and crash recovery together.

## Personas and jobs
- **Agent developer:** reproduce a failed tool sequence locally and compare fixes.
- **AI platform engineer:** enforce test suites before model/prompt deployment.
- **Backend engineer:** prove safe retries and checkpoint recovery for supported operations.
- **Security reviewer:** inspect authorization decisions and approval audit evidence.

## Primary user journeys
1. Register existing agent → validate scenario → execute against simulated tools → inspect assertion report.
2. Inject `timeout_after_commit` → see committed state despite timeout → catch unsafe duplicate retry.
3. Capture managed-tool interactions (M2.1) → replay exact recorded calls offline (M2.2) → compare managed interactions and agent output (M2.3).
4. Submit durable workflow → crash worker → recover from persisted checkpoint (M3).
5. Approve sensitive tool action → audit and resume (M4).
6. Browse trace, effects, and costs in local UI (M5).

## Functional requirements by milestone
**M1:** callable/async adapter, schema v1, isolated scenario state, deterministic fault rules, committed-effect accounting, assertions, JSON reports, CLI.
**M2.1:** opt-in versioned capture at explicitly registered Python tool boundaries,
with redacted bounded local artifacts. **M2.2:** strict offline replay through a
replay-only managed-tool boundary; unavailable capture data fails closed and
historical effects are not recommitted. **M2.3:** compare replayed managed
interactions and agent output against source evidence with explicit unavailable
assertion/state categories. **M2.4:** optional LangGraph adapter with state
mapping and Agentrix-managed tool integration. **M2.5:** provider-neutral model
and retrieval boundaries, offline-first RAG reliability testing, provider fault
injection, capture/replay, and regression reuse. **M2.6:** cross-milestone
integration hardening, security review, acceptance testing, release verification,
and CI readiness. Multi-run baseline management and broader provenance comparison
remain deferred follow-up work, not implemented M2.6 capabilities.
**M3:** Rust durable workflow state and orchestration (Tokio/Axum), SQLx/PostgreSQL transactions and recovery, lease-based scheduling with fencing, retry/cancel, and eventually a versioned HTTP/JSON protocol to Python workers. M3.3 currently supports sequential registered Rust handlers only; Python dispatch, advanced retries, and external-effect reconciliation are later M3 work.
**M4:** Rust-backed policy/approval enforcement and audit.
**M5:** OpenTelemetry instrumentation, Rust query APIs, and a React/TypeScript dashboard backed by real data.
**M6:** Rust distributed coordination with Redis Streams as non-authoritative delivery hints, multiworker execution, and measured benchmarks.

## Nonfunctional requirements
- Local M1 works without network, cloud account, database, or Docker after dependencies installed.
- Scenario/run formats versioned; errors explain invalid paths.
- Reports atomic and machine-readable; no silent partial success.
- Secrets redacted; untrusted scenario files cannot execute arbitrary code.
- Benchmark claims backed by reproducible measurements.
- Extension APIs stable only after documented versioning policy.

## Out of scope
Model training, generic agent builder, hosted service in MVP, universal external exactly-once, automatic interception of arbitrary third-party code.

## Success metrics
M1: reference tests catch real unsafe duplicates; CLI exits correctly; clean-install checks pass.
M2: replay uses zero live calls and reports missing captures.
M3: crash recovery verified at each checkpoint boundary.
M6: publish actual measured reliability and performance, including failures.
