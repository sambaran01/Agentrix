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
3. Capture model/tool outputs → strict replay offline → compare versions and divergences (M2).
4. Submit durable workflow → crash worker → recover from persisted checkpoint (M3).
5. Approve sensitive tool action → audit and resume (M4).
6. Browse trace, effects, and costs in local UI (M5).

## Functional requirements by milestone
**M1:** callable/async adapter, schema v1, isolated scenario state, deterministic fault rules, committed-effect accounting, assertions, JSON reports, CLI.
**M2:** versioned event capture, strict replay, regression comparison, optional LangGraph adapter.
**M3:** Rust durable workflow state and orchestration (Tokio/Axum), SQLx/PostgreSQL transactions and recovery, lease-based scheduling with fencing, retry/cancel, and a versioned HTTP/JSON protocol to Python workers.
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
