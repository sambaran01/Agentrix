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
**M3:** Rust durable workflow state and orchestration (Tokio/Axum), SQLx/PostgreSQL transactions and recovery, lease-based scheduling with fencing, retries/cancellation, and external-effect reconciliation. M3 starts with sequential registered Rust handlers.
**M4:** Authenticated worker registration and remote Rust execution (M4.1–M4.2), followed by allowlisted pure Python worker execution with optional LangGraph/LangChain adapters (M4.3), RAG reliability testing (M4.4), observability (M4.5), and release hardening (M4.6) under the current milestone scope. The formerly listed policy/approval scope is deferred; effectful remote Python handlers remain unsupported until the external-effect protocol covers them.
**M5:** React/TypeScript developer dashboard backed by accepted M4.5 query APIs. OpenTelemetry export is scoped to M4.5 and remains incomplete until its acceptance evidence passes.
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
## M4.4 RAG reliability
M4.4 provides optional managed vector-store adapters, deterministic embeddings
and retrieval-fault simulation, ranking metrics against explicit judgments,
and evidence-based answer checks. Adapter calls use the M2 managed retrieval
boundary; strict replay consumes captured data and does not access a live store.
These checks improve testability but do not prove semantic factuality,
prompt-injection resistance, or correctness of unjudged documents. The active
M4.4 task is scoped to RAG reliability by the current milestone request; the
older M4 policy/approval scope is deferred and is not implemented here.
Chroma is an optional dependency with currently unpatched advisories; use the
restrictions documented in `docs/SECURITY.md` and do not expose its Python
server.

## M4.5 observability status
The implementation provides bounded attempt-bound diagnostics, optional OTLP
export, graph/chain callback summaries, retention, workflow timeline/trace/
metrics/explanation, and worker inspection. It does not yet have full mixed
worker acceptance, a measured performance baseline, or a process-level OTLP
outage acceptance. Callback coverage is limited to instrumented framework APIs.
The M4.5 milestone remains incomplete; see
`docs/M4_OBSERVABILITY_ACCEPTANCE.md`.
