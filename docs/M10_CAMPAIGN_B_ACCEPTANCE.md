# M10 Campaign B — Performance, concurrency and endurance acceptance

Status: **BOUNDED LOCAL CAMPAIGN COMPLETE WITH DOCUMENTED LIMITS**, 2026-10-29
(Asia/Calcutta). Required bounded soaks, real local baselines/recovery/browser
probes and final local regression passed. Untested cases below are not passes.
This grants no universal capacity, security or production release certification.
Raw artifacts use UTC.

## Scope, revision and isolation

HEAD `25d1b031e45238ebd5297d0273ac4ac907765809`, branch `main`, with preserved
M9/RC1/Campaign A dirty work. Version0.1.0. No provider/UI feature expansion,
cloud calls, models, hosted CI, commit or push. Python remains SDK/execution;
Rust coordinator and PostgreSQL remain authoritative; Redis is a wake hint.
DAG roots remain serial per workflow. M7/fencing/durability/diagnostics stay on.

The scoped plan is `tasks/m10-b/plan.md`. The shared infrastructure/run ID is
`fa66757871df4b9b99a369eaaa31913d`. Machine-readable reports, per-second process
resources, bounded DB observations, per-minute persisted latency cohorts,
Docker metrics, sanitized logs and final manifests are retained under
`target/benchmark-results/m10b/fa66757871df4b9b99a369eaaa31913d/`.
Artifacts are local/ignored, so retain them separately from source archives.

## Environment and safety

- Windows host: Intel Core i5-1235U, 10 physical/12 logical cores; 8,301,043,712
  bytes visible RAM (about7.73GiB). CPU catalog clock is not a measured boost rate.
- Initial available RAM878,911,488bytes; after continuation1,409,835,008bytes.
  Initial disk free4,686,422,016bytes, after continuation3,179,335,680bytes.
  These are point observations on a shared laptop, not reserved resources.
- Docker Desktop Engine29.9.2, 12 exposed CPUs, 3,962,191,872bytes memory;
  local named-pipe endpoint verified. Cached images only, no pulls/downloads.
- Owned PostgreSQL18.6/pgvector0.8.7 at127.0.0.1:33559: memory384MiB, CPU2,
  max_connections64, shared_buffers32MiB, work_mem2MiB. Coordinator pool8.
- Owned Redis7-alpine at127.0.0.1:33560: memory64MiB, CPU1. Exact M10B and
  M6 ownership labels permit only scoped outage control/cleanup.
- PostgreSQL fsync, synchronous_commit and full_page_writes all ON. Coordinator
  and Rust workers log INFO; diagnostics ON, no exporter; no logging suppression
  was used to obtain a benchmark score.
- Initial topology one Rust +one Python independent worker process, concurrency2
  each; existing registry/allowlists and 4s timeout drive intentional retry cases.
- Stop on two consecutive samples with available RAM<384MiB, disk<2GiB or owned
  process-tree RSS>1GiB; stop on hostCPU>=90% for30 consecutive approximately1s
  samples. Monitoring/SQL overhead makes sampling intervals slightly longer.
- Stop concurrency escalation on any invariant failure, measured error, p95 of
  the slowest workload>30s or>3x prior level, or resource guard. Higher levels
  are targets, not mandatory. Only one load profile runs at a time; no tests,
  builds, browser benchmarks or second load generator overlap measured runs.

## Methodology and workload boundaries

The existing `benchmarks.distributed.run_stress` is wrapped by the resource
monitor `benchmarks/performance/run_campaign.py`. Setup/migrations/registration,
one warmup per six workloads, final evidence and teardown are excluded from the
child's measured interval. Wrapper outer time includes them and is separately
reported. Closed-loop batches offer C concurrent workflows then wait for the
batch; this is not an open-loop arrival-rate or sustainable requests/sec claim.
Two trials per safe level use max(12,2*C) measured workflows. The seed is462026.

The serial ladder/soaks use the existing six-workload mix: Python three-step
pure echo, mixed Rust/Python, LangGraph, deterministic fixture RAG, intentional
first-attempt timeout/retry, and twelve-step diagnostic graph. Fixture RAG is
not real semantic retrieval. Dedicated nine durable fixtures and separate SDK,
real pgvector/synthetic-vector and local fake-HTTP probes are additional cases,
not silently substituted into the mix. See [workload definitions](M10B_WORKLOADS.md).

Completed E2E latency excludes failed outcomes; failed elapsed times have their
own cohort/count. Offered submissions, client-observed workflow IDs, unknown
submission outcomes and completed workflows are distinct. A missing create
acknowledgment is not proof that no durable workflow was created. Percentiles
are descriptive with sample counts; small n p99 is not a tail guarantee.
First-step queue delay is DB creation to ordinal0 attempt1; later DAG readiness
and worker result-send boundaries are not persisted and remain unavailable.

## Throughput, latency and bounded capacity

The pilot completed 12/12 workflows. Two trials at each C=1/10/25/50 passed;
C=100 completed 200/200 but worst-workload p95 reached 61.376 seconds, above
the 30-second escalation limit. There was no second C100 trial and no
C250/500/1000 test. C50 is the highest tested ladder level within this latency
rule, not a universal production capacity rating.

| Offered C | Trial 1 / trial 2 completed workflows/s | Worst workload p95, ms |
|---:|---:|---:|
| 1 | 0.969 / 0.919 | 4,295 / 4,315 |
| 10 | 1.468 / 1.378 | 8,417 / 8,211 |
| 25 | 1.475 / 1.731 | 16,967 / 14,442 |
| 50 | 1.765 / 1.769 | 28,237 / 28,134 |
| 100 | 1.626 / not run | 61,376 |

Every profile observed all accepted workflow IDs and zero accepted terminal
failures/unknown submission IDs. The retry-heavy batch barrier and two Python
slots account for much of this mix's queueing. Do not interpret its 1–2
workflows/s as the rate of a single no-op or simple echo.

Independent rolling-semaphore cohorts measured 40 workflows per configuration
with persistence validation outside the timed interval. At C10 with one Rust
and one Python worker: Rust no-op 20.578 workflows/s (p50/p95/p99
459.667/510.226/549.029 ms); Python echo 19.350 (492.792/549.074/569.848 ms);
mixed two-step 18.319 (527.999/580.835/644.984 ms). These short cohorts do not
establish sustained capacity. Two-Rust/two-Python cohorts and all nine durable
case distributions are retained in `cases-2plus2.json` and `cases-1plus1.json`.

Full per-workload p50/p95/p99, sample counts, resource tables, topology and API
comparisons are in [result tables](M10B_RESULT_TABLES.md) and machine-readable
`summary-tables.json`. Global throughput, persisted attempt metrics and first
step queue measurements have distinct boundaries; task claim-request latency,
worker result-send latency and all-step eligibility delay remain unmeasured.

The 30-minute mix accepted all 2,340 submission attempts (1.297/s), recorded
8,190 attempts (4.539/s), 7,800 successful attempts (4.323/s), 390 intentional
retries (0.216/s) and zero lease expirations. These are counts divided by this
harness's measured interval, not global RPC claim/service rates. The 10-minute
mix had 2,085 attempts, 1,986 successes, 99 retries and zero lease expirations.
The retry workload deliberately comprises about one-sixth of workflows.

| Persisted boundary | 30-minute n | p50 / p95 / p99, ms |
|---|---:|---:|
| First-step creation to first attempt | 2,340 | 84.564 / 1,004.626 / 1,147.303 |
| Claim to reported handler start | 8,190 | 19.157 / 39.590 / 52.392 |
| Attempt start to commit | 8,190 | 36.337 / 111.313 / 4,049.708 |
| Handler start to commit | 8,190 | 17.272 / 62.035 / 4,019.224 |

The four-second tail includes intentional timeout attempts; these are not
pure handler-duration distributions. C50 trial1 first-step queue p95 was
24,748.431 ms while claim-to-handler p95 was 69.815 ms, consistent with
backlog/slot pressure rather than a measured slow SQL claim path. See
`task-boundaries.json` for all counters and selected profile distributions.

## Endurance and resource growth

| Soak | Measured seconds | Completed | Completed/s | Failure / unknown IDs |
|---|---:|---:|---:|---:|
| 10-minute baseline, C1 | 600.067 | 597/597 | 0.995 | 0 / 0 |
| 30-minute sustained, C5 | 1,804.332 | 2,340/2,340 | 1.297 | 0 / 0 |

All stored workload invariants passed. Whole-wrapper peak owned process-tree
RSS was 213.7/214.6 MiB; minimum available host RAM 517.0/664.2 MiB. Database
growth was 14.62/55.21 MiB with retained evidence; sampled peak connections
7/64 and 9/64. No resource guard stopped a profile. A single short-soak disk
sample was about 2,005.5 MiB, below the 2 GiB floor, but did not meet the
two-consecutive-sample stop rule. Brief high CPU samples likewise did not
meet the 30-consecutive-sample CPU rule. This is not a claim that every
instant stayed above the resource floor.

First/last populated UTC-minute tables retain workload-specific latency and
backlog observations. They are partial-minute completed-workflow cohorts,
not identical cohorts or exact soak boundaries. No unbounded backlog was
observed at the sampled load; that does not prove absence of leaks. Windows
working-set trimming makes decreasing RSS unsuitable as a leak-free claim.
The wrapper records process CPU/RSS/thread/Windows handle counts; no complete
heap, allocation, OS-wide file-descriptor or event-retention policy study was
performed. Only the recording microbench has Python tracemalloc evidence.
A 30-minute soak does not establish 24-hour or production stability.

Across 82 periodic Docker observer samples, PostgreSQL peaked at 149.5 MiB
container memory and 47.81% Docker CPU; Redis at 7.902 MiB and 2.41%. These
are sampled container counters across the observer window, not simultaneous
peaks or host CPU percentages. Full per-process samples remain in JSONL.

## PostgreSQL, Redis and scheduling findings

Read-only SQL snapshots and bounded EXPLAIN plans are retained in each
`database-profile.json`. Blocking/deadlock samples showed no contention
bottleneck at these loads; connection usage stayed below the configured
pool/database limits. Sampling can miss short waits. Candidate scheduler
EXPLAIN is a **local-mode structural estimate**; benchmarks execute remote
workers, so it is not the exact remote claim-query plan. No schema/index,
pool-default, cache or product scheduling change was justified by this evidence.

Two repeated polling-only profiles completed 60/60 workflows at 1.734 and
1.717 workflows/s. Redis-enabled request counters/preflight show configured
wake hints; actual hint consumption is not directly instrumented. During
the explicit Redis outage, unavailability was verified and a PostgreSQL claim
was observed after 1,025.7 ms. All 40 workflows completed. Only the owned Redis
container was stopped/restored. Redis is not authoritative.

Four long (1,000 ms) tasks were offered before four short (50 ms) tasks.
Short-task p95 was 2,739.6 ms with 1+1 workers versus 1,440.3 ms with 2+2;
all eight completed with one attempt each. This demonstrates head-of-line
queueing and additional-worker relief, not a starvation bound or fairness SLA.
Independent worker participation is asserted. Multiple DAG roots still execute
serially within one workflow, as specified by the existing architecture.

## Recovery and correctness under active work

| Injection | Actual local evidence | Limits |
|---|---|---|
| Coordinator crash/restart | 40/40 completed; one lease expiration; ready in 239.458 ms | Readiness is not end-to-end recovery time; hook leaves workflow recovery latency null |
| Python worker crash | Verified all three captured launcher/descendant PIDs exited; 40/40 completed; one lease expiration | One Rust plus two Python workers; hook leaves workflow recovery latency null |
| Redis stop/restore | 40/40 completed; PG claim while Redis unavailable | No full recovery-drain metric |
| PostgreSQL pause/unpause | 12/12 completed; 2 RUNNING +10 PENDING before fault; 3,469.85 ms pause/control interval; 5,756.63 ms unpause-to-drain | Single bounded 3-second connectivity stall, not prolonged database failure or a fault during the 30-minute soak |
| Queued and active cancellation | 20-workflow burst, all initially PENDING; queued cancel remains terminal after browser probe; 256-step active workflow canceled | Pure registered local handlers; no external side effects |
| Timeout/throttling | Actual local fake HTTP provider, intentional remote timeout/retry workload and regression fault matrix | No paid/live model capacity claim |

PostgreSQL recovery uses `run_pg_recovery.py`, the same isolated case
orchestration, 12 pure one-second delays, exact container-name/campaign-label
checks, loopback publication checks, RAM/disk preflight and `finally` unpause.
Its five ownership-denial unit cases passed. Persisted workflow/step results,
one completion event per workflow/step, contiguous sequences and terminal-state
monotonicity were checked. Outputs match submitted values. No lost accepted
workflows, duplicate successful steps or invalid committed transitions were
found in this probe. This does not assert exactly-once external effects.

The original worker fault passed functional recovery but did not prove the
launcher descendants died; it is superseded by `fault-worker-verified-*`.
Pure workloads and existing effect-contract regression counters are separate
evidence. There was no external side-effect experiment under sustained load.

## SDK, replay, pgvector and simulated inference

The separate microbench ran 3 warmups +20 observations per case:

| Case | p50 / p95 / p99, ms | Provenance |
|---|---:|---|
| Recording | 13.527 / 16.698 / 19.344 | Real SDK local simulation and artifact I/O |
| Strict replay | 22.354 / 24.815 / 25.141 | REPLAYED outcomes, zero live provider calls |
| Fixture load plus vector index | 7.400 / 9.143 / 9.867 | Real PostgreSQL/pgvector, 20 documents, fake 32D token-hash vectors |
| Retrieval | 29.630 / 55.385 / 62.417 | Same tiny synthetic-vector fixture; not semantic-model quality |
| Simulated model latency | 62.390 / 64.505 / 64.898 | Existing Ollama adapter against loopback fake HTTP with 50 ms delay |

Recording artifacts averaged 2,015.2 bytes; tracemalloc peak was 8,655,975
bytes including warmup/profiling overhead. Index creation itself has a
separate statement timer. A 20-row table is not evidence of HNSW utilization
or realistic corpus scaling. Warm query-embedding cache state is explicit.
Fake HTTP handled 23 delayed requests plus one throttle and one timeout;
external model requests were zero. No semantic/live-provider inference is
claimed from deterministic vectors or fixtures.

## Studio/API/browser acceptance

Actual coordinator/Rust worker/Python worker/Studio API/Vite were run on
loopback 8080/8765/5173 against a separate owned database. Edge used an isolated
profile with Chromium sandbox enabled and external requests blocked. All ten
Studio routes, persisted M7 refresh, registered Simulation Lab assertions,
security probes and successful backend connectivity passed.

The final verified 256-node graph rendered all persisted rows in 2,814.6 ms
(DOMContentLoaded 896.9 ms). During a 20.01-second polling window, 19 API
responses were all 200, 481,268 bytes total, about 0.95 requests/s;
p50/p95/p99 header latency was 47.70/106.70/106.70 ms. Workflow list/detail
polled four times each and paginated step status eleven times. No automatic
attempt/trace polling was observed while no node was selected.
Trace-tab click to successful trace API response took 1,026.0 ms and following
animation frames 1,450.2 ms. Those are Playwright interaction boundaries,
**not INP**. No browser page errors or external requests occurred.

Ten direct API endpoints had 3 warmups +20 successful reads each during active
workflow execution. Endpoint p95 ranged 4.35–17.63 ms, largest response 51,435
bytes. Workflow/step/trace pagination bounds were checked; detailed
p50/p95/p99 and response sizes are in the result tables. Evaluation and approval
collections were small/empty (42/34 bytes), so those timings do not establish
large evaluation/approval dataset capacity. One browser is not multi-user load.
Earlier helper failures (partial retry policy and wrong offset query) are
retained. The first successful run was `console/m10b-console-da5e34b754fb/report.json`:
render 2,223.8 ms, trace click/API 460.3 ms and following frames 686.9 ms.
Those first timings remain in the result tables. Review then found a vacuous
workflow-list pagination assertion: it checked a list while the API returns
an `items` envelope. The legacy logic reproduced three failing regression
cases; corrected checks passed nine cases. The final actual-stack repeat,
`console/m10b-console-9ffe669ac41f/report.json`, passed the stricter workflow,
step and trace bounds and provides the final timings above. This variation
is not evidence of an optimization or a production response-time guarantee.

## Optimizations and before/after disposition

| Finding / change | Evidence | Disposition and correctness |
|---|---|---|
| Worker-slot saturation in retry-heavy mix | Matched C10, 60 workflows/trial: two slots 1.667/1.631 workflows/s; four slots 1.885/1.988 | About +17.4% in mean achieved rate; nonoverlapping two-trial ranges. Configuration tuning only, not a default change or significance/long-soak claim |
| More independent workers | Two Rust +two Python workers: 2.102/2.095 workflows/s versus 1.667/1.631 for 1+1 | About +27.2% descriptive mean; RSS about 330 MiB versus 216 MiB. Additional resources, not free algorithmic improvement |
| Windows launcher-only crash/stop | Synthetic process-tree tests failed before fix and passed after; verified live crash rerun records all descendant exits | Benchmark process control now captures identities and stops owned descendants; no product execution semantic change |
| Wrapper lock leak on artifact-write error | Red/green artifact failure test | Context manager now releases exact owned lock across reporting exceptions |
| Failed latency mixed with successful latency / lost create ACK mislabeled | Contract unit coverage | Successful and failed cohorts separated; no-ID submissions classified as unknown outcomes |
| Hypothetical SQL/cache/polling rewrite | No measured SQL/lock/pool bottleneck | Not introduced; no durability/auth/observability concession |

No product Rust scheduling, M7, provider, persistence or approval semantics
were changed by Campaign B. Existing dirty product changes predate this
campaign. Benchmark files, tests and evidence/docs comprise the campaign work.

## Regression and release disposition

A first overlapping regression
attempt produced Python 1,115 passed/4 timeouts and frontend 222 passed/27
failed. Preserve these results; do not call that attempt green. A complete
serialized Python rerun passed **1,119 tests, 1 Windows symlink privilege skip,
9 live tests deselected**, in 197.79 s with unchanged assertions/deadlines.
After the additional PG-recovery and pagination cases, the **final full suite
passed 1,133 tests, 1 skip, 9 deselected in 263.20 s**. No deadline was raised
or failing test deselected. The only skip is real OS symlink privilege; live
calls were excluded by the existing explicit live-test profile.

| Check | Final actual result | Evidence under `target/benchmark-results/m10b/regression/` |
|---|---|---|
| Python full installed integration profile | 1,133 passed, 1 skipped, 9 live deselected | `python/pytest-final.log`, exit 0 |
| Ruff / formatting | PASS; 356 files already formatted | `python/ruff-final.log`, `format-final.log` |
| SDK mypy | PASS, 120 source files | `python/mypy.log` |
| CLI help | PASS | `python/cli.log` |
| Rust workspace | 234 passed, 16 normally ignored | `rust/test-workspace.log`, exit 0 |
| Explicit crash/worker process tests | 8 +4 passed | `rust/process.log`, exit 0 |
| Explicit Redis security/lifecycle | 3 +1 passed | `rust/redis.log`, exit 0 |
| Rust fmt / Clippy / build | PASS | `rust/fmt.json`, `clippy.json`, `build.json` |
| Frontend tests, one worker | 249 passed, 31 files, 82.44 s | `frontend/test-single-worker.stdout.txt` |
| Frontend typecheck / lint / production build | PASS | `frontend/report.json` and captured per-command logs |
| Real M7, crash/PG restart/replay | PASS within full suites and actual browser probes | Python/Rust logs plus final console report |
| Git diff validation | PASS | `git-diff-check.log`, exit 0 at campaign root |

Frontend build produced 28 files totaling 1,114,981 bytes including notices;
largest JS chunks remain the existing split Overview 407.77 kB and entry
338.24 kB (uncompressed). No frontend source/bundle optimization was justified
or introduced in B. The first failed frontend stream was not durably captured;
its transcribed summary is labeled as such. The passing single-worker stream
is retained in full. Initial Rust invocations with the wrong DB variable and
sandbox OS10013 loopback denial remain separate failed setup logs; corrected
approved local execution passed, without changing event-loop/security policy.

The SDK typecheck does not claim strict typing of every benchmark script.
An exploratory benchmark mypy run encountered untyped optional transport
dependencies and fetchone optionality; no suppression was added to force green.
Ruff also found one pre-existing Windows-1252 em dash in the dirty roadmap;
that byte was converted to UTF-8 with text preserved so the full format check
could read the file. SDK interfaces and M7 semantics were not affected.

Live APIs remain excluded; the actual Windows symlink test is blocked by
missing OS privilege. Existing RC1 RSA advisory/license/security release gates
are not resolved by a performance campaign. There is no hosted CI result.

## Reproduction and evidence retention

Run from the repository root in an approved local Windows environment. Use
cached images and fresh uniquely labeled loopback PostgreSQL/pgvector +Redis
services; never substitute a shared database/container. Recreate the topology
and safety settings above, then use the actual scripts (not a hosted load tool):

```powershell
uv --cache-dir target/.uv-cache run --locked python -m benchmarks.performance.run_campaign --help
uv --cache-dir target/.uv-cache run --locked python -m benchmarks.performance.run_cases --help
uv --cache-dir target/.uv-cache run --locked python -m benchmarks.performance.microbench --help
uv --cache-dir target/.uv-cache run --locked python -m benchmarks.performance.run_pg_recovery --help
uv --cache-dir target/.uv-cache run --locked python -m benchmarks.performance.run_studio --help
```

`run_campaign` needs `--database-url`, `--name`, `--output-dir`, production
release binaries, optional loopback Redis endpoint; C1/10/25/50 use
`--workflows max(12,2*C) --concurrency C`. Repeat each safe level twice.
For soaks use `--duration 600 --concurrency 1 --timeout 900` and
`--duration 1800 --concurrency 5 --timeout 2100`. Setup/warmups remain excluded.
Use the same six-workload seed and apply the stop conditions before escalating.

`run_cases --fairness-cohorts --throughput-cohorts` adds bounded 40-workflow
cohorts; repeat with `--rust-workers 2 --python-workers 2`.
`run_studio` currently uses the documented isolated ports and database name;
pre-create only that campaign-owned database, supply `--coordinator` and
`--worker` binaries with test-support for the existing M7 acceptance harness,
and installed Edge/Playwright as documented in its source. It never invokes
a model. `run_pg_recovery` requires the actual campaign label and exact owned
container name; no ownership match means no fault is injected.

Regression commands are the repository Python/Rust/frontend checks from
AGENTS.md. Set the owned test DSNs, coordinator/worker test-support binaries
and `AGENTRIX_M46_PG_CONTAINER`; include public pgvector extension. Run database
restart tests exclusively. Use `python -m pytest` for focused repository
benchmark imports, `-o faulthandler_timeout=120` for diagnostic stalls, and
frontend `npm test -- --run --maxWorkers=1` on this constrained host. Do not
raise test deadlines or deselect failures. Rust tests use one test thread and
one build job; process tests require explicit test-support and `--ignored`.

All measured profiles, logs, CSV/JSON summaries and checksums are retained under
`target/benchmark-results/m10b`; this ignored local evidence must be copied
separately if distributing a source archive. Final source/evidence manifest
is `fa66757871df4b9b99a369eaaa31913d/manifest.json`; aggregate status is
`final-summary.json`, metric tables `summary-tables.json` and `profiles.csv`.
`baseline-status.txt` and `final-status.txt` record the dirty tree separately
from HEAD. Hashes identify retained files; they are not cryptographic signatures.
Original profile hashes and final fixed harness source hashes can differ:
lock/report/normal-cleanup fixes occur outside measured execution intervals;
worker crash acceptance was explicitly rerun with the corrected process-tree
fault. No historical measurement is relabeled as running newer source.

## Changed files and cleanup

Campaign B adds `benchmarks/performance/` runners, fixtures, read-only DB
profiling and isolated browser probe; `tests/test_m10b*.py`; `docs/M10B*.md`;
this report and `tasks/m10-b/`. It adjusts only benchmark instrumentation and
owned process cleanup in `benchmarks/distributed/run_stress.py` and
`benchmarks/observability/run_baseline.py`. The roadmap adds the bounded B
disposition and repairs its single non-UTF-8 punctuation byte. Existing dirty
Rust/SDK/product changes belong to earlier work and were preserved.

After all tests, PostgreSQL returned SELECT 1 and Redis PONG, neither paused.
Exact campaign labels/names/loopback bindings were verified. Both owned
containers and their attached anonymous volumes were removed; absence was
checked in `target/benchmark-results/m10b/cleanup.json`. App PIDs launched by
the Studio runner were stopped in its finally block; benchmark process-tree
cleanup uses captured PID/create-time identities. No unrelated process,
container, named volume, database or private `.agentrix` artifact was deleted.
No commit, push, paid request, hosted CI or AWS action was performed.

## Remaining limits and recommendations

- No open-loop overload, C250+, 24-hour soak, multi-host deployment or
  multi-browser production load. C100 already violated this run's latency rule.
- Faults were separate bounded profiles, not multiple simultaneous failures
  during the 30-minute soak. PostgreSQL pause is not a prolonged restart,
  network partition or disk-full experiment; full regression separately tests
  a real disposable PostgreSQL restart during an active workflow.
- No external exactly-once claim, full heap/FD proof, high-cardinality
  evaluation retention test, model quality/cost test or large vector corpus.
- Use workload-specific per-minute metrics to choose slot count; validate a
  longer soak before deploying the four-slot configuration. Do not increase
  database pools or add caches/indexes without a measured query bottleneck.
- The current local capacity envelope is hardware/configuration-specific.
  Repeat on a quiet dedicated host with ample disk/RAM before setting an SLO.
