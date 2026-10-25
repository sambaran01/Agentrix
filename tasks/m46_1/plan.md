# M4.6.1 Execution Plan: Fault Coverage, Liveness, and Performance

## Overview

Close the evidence gaps left open by M4.6 by extending the existing real-process and PostgreSQL acceptance infrastructure, investigating the prior intermittent liveness assertion, measuring the current throughput ceiling before considering changes, and completing telemetry-shutdown and security checks. This work does not begin M5, claim production readiness, commit, or push.

## Existing protections and observed gaps

- PostgreSQL remains authoritative; claims, results, registration generations, leases, fencing, cancellation, and duplicate receipts use existing durable state and transactional checks.
- The existing M4.6 runner starts a disposable loopback pgvector container and real coordinator/workers. The acceptance report records 146 Rust tests (2 ignored and explicitly run), 405 Python tests, and one earlier unexplained liveness failure followed by 12 successful combined-process runs.
- The current report explicitly lacks pool-exhaustion and slow-query/transaction-contention execution evidence and end-to-end exporter shutdown duration under collector outage.
- Existing stress results increase from 1.685 workflows/s at concurrency 10 to 1.798 at 100; this is descriptive evidence, not a demonstrated capacity limit or identified bottleneck.
- `tasks/plan.md` and `tasks/todo.md` at repository root are pre-existing untracked user files. This plan and its checklist are isolated under `tasks/m46_1/`.

## Decisions and constraints

- Reuse `scripts/run_m46_distributed_stress.ps1`, the existing test database URL contract, and the PostgreSQL integration support. Do not start, configure, or stop host PostgreSQL.
- Keep PostgreSQL-heavy test execution serialized. Agents may inspect and prepare independent changes concurrently, but only one database-backed acceptance command runs at a time.
- Keep test ownership separate: real process faults, PostgreSQL contention, liveness reproduction, performance harness, and isolated security regressions each own distinct test or benchmark files. The primary agent alone edits shared acceptance documents and roadmap status.
- Prefer observable process/network/database fault triggers. Add fault hooks only when existing interfaces cannot deterministically exercise a boundary; keep any hooks unavailable to workflow payloads and inert in normal execution.
- Measure before changing scheduler, pool, worker, or exporter behavior. Do not add timestamps or derive metrics without an unambiguous source.
- Preserve the Chroma security blocker, at-least-once semantics, and all existing fencing/retry/effect guarantees.

## Workstreams and ownership

### A. Distributed fault injection — subagent

Own new process-fault coverage in `crates/agentrix-coordinator/tests/fault_injection_process.rs` and any narrowly scoped helper in a new adjacent test-support file. Cover registration/claim/lease/result/diagnostic interruption plus coordinator and worker termination and database disconnection where practical. Reuse current process and database support; report any required shared production hook to the primary before changing shared implementation.

### B. PostgreSQL reliability — subagent

Own `crates/agentrix-coordinator/tests/postgres_resilience.rs`. Inspect SQLx pool options, claim/renew/result transactions, lock ordering, and indexes; test bounded acquire/query behavior, pool pressure, slow queries, contention/deadlock rollback, and recovery. Make only minimal evidence-supported correctness fixes; avoid migrations unless required and separately reviewed.

### C. Liveness — subagent

Own `scripts/repeat_m46_liveness.ps1` and `tests/test_m46_liveness.py` if a dedicated harness/regression is justified. Locate retained failure artifacts, identify the exact prior assertion, inspect process/heartbeat/claim/lease timing, and reproduce using bounded process tests. Classify the cause as product, synchronization, infrastructure, resource exhaustion, or unresolved. No primary/shared docs edits.

### D. Performance — subagent

Own `benchmarks/distributed/profile_scaling.py` and raw outputs under ignored `target/`. Establish whether client pacing, work definition, or platform scheduling limits throughput. Vary one factor at a time (1/2/4 workers, concurrency, diagnostics, safe poll interval, and pool size where configurable), collect stage timings only when directly measurable, and rank measured bottlenecks. Do not optimize in the profiling phase.

### E. Security/release audit — subagent

Read-only audit of authentication, authorization, worker trust, protocol bounds, redaction, CI, release artifacts, and the four Chroma advisories. Own only a new isolated regression test file such as `tests/test_m46_security_regression.py` if a confirmed gap needs a test. Do not change dependency locks, milestone status, or shared documentation.

### Primary agent

Own `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`, `docs/TESTING_STRATEGY.md`, `docs/EXECUTION_MODEL.md`, `docs/SECURITY.md`, `docs/DECISIONS.md`, and `ROADMAP.md`. Serialize database runs, review agent changes, integrate only minimal confirmed fixes, run full regression and acceptance, and record actual results. Own telemetry shutdown acceptance in an isolated test file unless assigned later without overlap.

## Ordered tasks

1. **Preflight and baseline:** confirm existing docs/contracts, database runner prerequisites, test entry points, current git state, and retained artifacts. Record baseline benchmark command/configuration and rerun a baseline sample only after database test scheduling is clear.
2. **Parallel investigations:** dispatch A–E with disjoint file ownership. Findings first; no shared coordinator source edits. Agents report exact reproduction commands, evidence, failures, and untested boundaries.
3. **Focused test additions:** land process and PostgreSQL tests in separate files; add liveness regression only if evidence supports it; add security tests only for confirmed gaps. Keep DB execution serialized and each command bounded.
4. **Telemetry shutdown:** test healthy receiver, unreachable/disconnecting receiver, and outage shutdown in real worker/application processes. Measure shutdown duration and observable export/drop/pending values only; explicitly retain unavailable SDK counters.
5. **Liveness campaign:** run up to 30 standard, 10 constrained/perturbed, and 10 delayed-fault repetitions when environment/time allow. Record actual run counts, seeds, PIDs, worker generations, heartbeat/claim/lease/attempt/fencing/result evidence, and each failure assertion. Do not classify later passes alone as resolution.
6. **Throughput campaign:** benchmark one, two, and four workers; concurrency levels; diagnostics on/off; and safe polling/pool variations one at a time. Verify workload identity, warmup exclusion, client pacing, and no concurrent DB suite. Optimize only after a measured bottleneck is established, then compare using the same harness.
7. **Integration and review:** primary reviews security/reliability implications and test assertions, resolves overlapping findings without weakening invariants, and updates the acceptance report and supporting docs. Update the roadmap only if the technical gate is actually met.
8. **Final verification:** run the requested full Rust/Python quality suites, explicit fault/PG/liveness/performance/telemetry/security/process acceptance, locked audit, and `git diff --check`. Report exact pass/fail/skip counts and any unavailable infrastructure.

## Acceptance criteria

- Required fault boundaries have real process/database evidence or are clearly listed as untested with the reason.
- Fault results preserve lease fencing, registration generations, idempotency, attempt history, retry budgets, cancellation, terminal state, external-effect uncertainty, and telemetry isolation.
- PostgreSQL connection acquisition, query timing, pool pressure, contention/deadlock rollback, and reconnection are verified with bounded timeouts.
- The previous liveness assertion is identified and evidence-classified; any product defect gets a regression test, otherwise residual uncertainty is stated honestly.
- Throughput bottlenecks are ranked using reproducible controlled measurements before any optimization; any retained optimization has baseline and same-condition after measurements.
- Exporter shutdown is bounded during healthy and failed receiver conditions; unavailable queue/drop counters remain marked unavailable.
- Full Rust/Python regression passes, with exact counts; no test is counted as passed because it was skipped.
- Documentation separates technical acceptance, release security, hosted CI, and production readiness. Chroma advisories remain a release blocker unless verified fixes are available.

## Risks

| Risk | Mitigation |
|---|---|
| Concurrent database tests contaminate results | Central primary schedules one DB-backed command at a time and uses the existing disposable cluster. |
| Liveness issue is not reproducible | Preserve assertion/log evidence and classify as unresolved or environmental only with supporting telemetry. |
| Fault hooks change normal behavior | Prefer socket/process/database faults; if needed, make hooks test-only, bounded, and unreachable from workflow input. |
| Performance data is dominated by environment variance | Repeat samples, report raw counts/variance and actual machine details, avoid significance claims, change one variable at a time. |
| “Fixing” metrics manufactures false precision | Derive only from authoritative event/timestamp boundaries; otherwise document unavailable. |
| Advisory cleanup masks release risk | Keep all Chroma advisory IDs and affected extras visible; do not add audit ignores or risk acceptance. |

## Plan ledger

- Ruling: preserve the user's existing root `tasks/plan.md` and `tasks/todo.md` and create this milestone-specific plan — those files are untracked and unrelated to M4.6.1 — cost if wrong: the M4.6.1 plan may live in a less familiar path, but it cannot destroy user work.
- Ruling: profile before changing scheduler, database pool, or worker concurrency — measured throughput alone does not identify the bottleneck — cost if wrong: a confirmed issue may take an additional measurement cycle before its fix.
