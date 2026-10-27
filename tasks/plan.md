# M4.5 Multi-Worker Acceptance and Observability Baseline Plan

**Goal:** Complete locally reproducible M4.5 evidence without beginning M4.6.

**Architecture:** Extend the existing Python durable E2E process-test conventions and Rust worker binaries. Add a standalone benchmark harness that runs fixed workflows against the same local PostgreSQL-backed coordinator in disabled, local-diagnostics, and OTLP modes, then report only measurements directly observed by the harness.

**Tech Stack:** Rust workspace, Python 3.12, uv, pytest, PostgreSQL, existing OpenTelemetry SDK/exporters, local OTLP receiver.

**Spec:** User request “Agentrix — M4.5.2: Final Multi-Worker Acceptance & Observability Performance Baseline”.

## Global Constraints

- Use only disposable infrastructure and preserve the existing untracked `.agentrix/` and `docs/superpowers/` paths.
- Do not modify the host PostgreSQL service, commit, push, accept security risk, or implement M4.6.
- Keep OTLP best-effort and telemetry payload-free; do not claim unavailable exporter queue/drop metrics.
- Do not claim queue wait or result-submission latency without unambiguous persisted timestamps.
- Run the repository-defined Rust and Python checks and record exact results.

## Review Focus

- Worker registration race or timeout: the suite must fail unless all required processes register before submission.
- Concurrent ownership and fencing: inspect PostgreSQL attempt/lease evidence and reject duplicate active ownership.
- Crash/restart and duplicate submission boundaries: verify stale result rejection, idempotent acknowledgement, and persisted history.
- Sensitive-data handling: assert synthetic markers are absent from storage, API/CLI output, process logs, and OTLP payloads.
- Benchmark comparability: use the same workflow fixtures, handlers, worker count, sample count, and database setup in all modes; report unavailable signals explicitly.

## Task List

### Phase 1: Combined process acceptance
- [ ] Compose one deterministic Python worker registry for mixed-framework and RAG scenarios.
- [ ] Add one real-process suite with a Rust coordinator, Rust worker, two Python workers, and Python durable client alive before submission.
- [ ] Cover mixed handlers, RAG diagnostics, concurrency/ownership, Python crash recovery, coordinator restart, duplicate result submission, cancellation, OTLP failure, sensitive-data checks, and retention.
- [ ] Use bounded synchronization/timeouts, sanitized logs, and unconditional process/database cleanup.

### Phase 2: Benchmark and resource evidence
- [ ] Add a standalone benchmark for simple, LangGraph, and deterministic RAG workflows in disabled/local/OTLP modes.
- [ ] Separate warmups from samples and report p50, p95, mean, DB growth, OTLP receiver counts, worker CPU/memory when measurable, and environment versions.
- [ ] Verify configured queue, batch, timeout, retry, failure-isolation, and shutdown bounds; mark unexposed queue pressure/drop data unavailable.
- [ ] Add focused checks for benchmark summaries and resource-bound configuration.

### Phase 3: Audit and acceptance record
- [ ] Derive queue-wait, result-submission latency, and global workflow-rate availability from current stored evidence; do not infer missing boundaries.
- [ ] Update `docs/M4_OBSERVABILITY_ACCEPTANCE.md` and testing guidance with exact commands, result tables, limitations, audit status, and local acceptance verdict.
- [ ] Run the exact locked Rust/Python regression commands, explicit process tests, benchmark, `uv audit --locked`, and `git diff --check`.
- [ ] Keep M4.5 incomplete unless every technical acceptance gate has fresh passing evidence; leave release security, hosted CI, and production readiness separate.

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| No disposable DB credentials or service | Real-process acceptance and benchmark cannot run | Inspect existing task-owned disposable setup; do not touch host PostgreSQL; report blockers precisely. |
| Existing framework registries overlap or are handler-specific | Combined suite may need a test-only registry factory | Compose only trusted existing deterministic handlers; keep it under tests. |
| OTLP queue depth/drop counters are not exposed | Resource-pressure conclusions could be overstated | Verify implementation bounds and report queue depth/drop counts as unavailable. |
