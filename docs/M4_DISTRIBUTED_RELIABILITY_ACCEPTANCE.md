# M4.6 Distributed Reliability Acceptance

**Evidence date: 2026-10-25.** This report records local evidence from this
Windows host. It does not claim hosted CI or production readiness.

## Gate verdicts

| Gate | Verdict | Evidence and limitation |
|---|---|---|
| M4.6 technical acceptance | **ACCEPTED LOCALLY** | Eight real-process fault injections, six PostgreSQL resilience cases, bounded Python OTLP shutdown, full local Rust/Python regression, benchmark profiles, and final liveness repetitions passed. A Python worker heartbeat sequence gap and a silent fatal-heartbeat exit path were reproduced and fixed with deterministic regressions. Historical pre-fix process failures remain recorded; their exact heartbeat response codes were not retained. |
| Release-security approval | **BLOCKED** | `uv audit --locked` exited 1: eight records for four unique Chroma advisories and no fix versions. No exception or risk acceptance was added. |
| Hosted CI | **UNVERIFIED** | No successful hosted run for the current work was available. Local checks do not satisfy this gate. |
| Production readiness | **NOT ASSESSED** | Requires a separate deployment, operations, and security decision. |

M4.5 remains technically accepted locally. This report does not start M5 or
implement worker drain/resume.

## Environment and topology

- Host: Windows 11 build 26300, AMD64 Intel64 Family 6 Model 154 Stepping 4,
  12 logical CPUs. Total memory and per-process CPU/RSS were unavailable because
  `psutil` was not installed.
- Python 3.12.10; Rust/Cargo 1.99.0.
- Disposable Docker image `pgvector/pgvector:pg18-trixie`; PostgreSQL 18.6 and
  pgvector 0.8.7. Each runner invocation generated a random temporary
  credential, bound the container to a dynamic loopback port, and removed the
  task-owned container and credential in `finally`. The host PostgreSQL service
  was not changed.
- Stress topology: one coordinator, two Rust worker processes, two Python
  worker processes, and one isolated PostgreSQL database. All four worker
  registrations were verified before submitting workloads. All workloads used
  deterministic fixtures, seed `462026`, and zero paid external LLM calls.
- Stress profiles used three warmups per workload; warmups were excluded from
  measured samples. The six workloads were pure, mixed-language, LangGraph,
  deterministic RAG, retry-heavy, and diagnostic-heavy.

The reproducible runner entry points are:

```powershell
pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 `
  -Workflows 10 -Concurrency 10 -Output target/distributed/m46-baseline-10.json
pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 `
  -Workflows 300 -Concurrency 50 -Output target/distributed/m46-moderate-50.json
pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 `
  -Workflows 600 -Concurrency 100 -Output target/distributed/m46-stress-100.json
pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 `
  -DurationSeconds 600 -Concurrency 50 `
  -Output target/distributed/m46-sustained-600s.json
pwsh -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 `
  -SkipStress -RunFullAcceptance
```

The full runner runs the locked Rust/Python gates, explicit ignored Rust
worker-process tests, database-gated retention/HTTP/dispatch tests, durable
Python process tests, OTLP outage and PostgreSQL restart tests, and the M4.5
observability benchmark. `-RunCombinedAcceptance` repeats the combined real
process test against a fresh disposable database. `-RunRustWorkerProcessAcceptance`
and `-RunPostgresRestartTest` provide focused process recovery entry points.
To exercise release executables, set `AGENTRIX_COORDINATOR_BINARY` and
`AGENTRIX_WORKER_BINARY` to release paths before invoking those focused entries.

Raw JSON reports are generated under ignored `target/`; they are intentionally
not committed as repository artifacts.

## Distributed stress results

All four profiles returned `status=passed`, zero failed workflows, zero
invariant failures, and participation by two distinct Rust and two distinct
Python worker processes. The 100-concurrency target completed; it was not
reduced for host limitations. Latencies are milliseconds and are reported per
workload because the harness does not treat heterogeneous workload timing as a
single comparable distribution.

| Profile | Requested concurrency | Completed workflows | Measured seconds | Workflows/s | Attempts / retries | DB growth | Diagnostic-table growth | Peak DB connections (active) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 10 | 60 | 35.60 | 1.685 | 210 / 10 | 1,998,848 B | 655,360 B | 14 (3) |
| Moderate | 50 | 300 | 170.58 | 1.759 | 1,050 / 50 | 7,905,280 B | 2,965,504 B | 16 (8) |
| Stress | 100 | 600 | 333.77 | 1.798 | 2,100 / 100 | 14,876,672 B | 5,922,816 B | 16 (6) |
| Sustained | 50 | 1,050 | 617.55 | 1.700 | 3,675 / 175 | 25,018,368 B | 10,231,808 B | 16 (7) |

The sustained run was requested for 600 seconds and measured 617.55 seconds
because the active concurrent batch was allowed to finish. It completed 175
samples per workload. At concurrency 100, each workload had 100 measured
samples. At concurrency 50, the moderate run had 50 per workload. Baseline had
10 per workload. All latency figures below are p50 / p95 / p99 in ms:

| Profile | Pure | Mixed | LangGraph | RAG | Retry-heavy | Diagnostic-heavy |
|---|---:|---:|---:|---:|---:|---:|
| Baseline (n=10/workload) | 1,258 / 3,628 / 4,242 | 1,865 / 3,741 / 4,395 | 520 / 3,604 / 4,473 | 420 / 2,375 / 2,388 | 4,723 / 6,866 / 6,995 | 1,618 / 2,182 / 2,198 |
| Moderate (n=50/workload) | 13,872 / 25,212 / 26,191 | 14,056 / 25,337 / 26,073 | 13,522 / 25,151 / 26,359 | 14,064 / 25,312 / 26,390 | 17,146 / 28,957 / 30,367 | 15,689 / 25,880 / 29,007 |
| Stress (n=100/workload) | 28,012 / 51,817 / 54,320 | 28,200 / 51,620 / 54,401 | 26,802 / 51,372 / 52,054 | 27,145 / 51,314 / 52,758 | 31,147 / 54,518 / 56,276 | 28,980 / 51,755 / 55,182 |
| Sustained (n=175/workload) | 13,735 / 27,226 / 27,824 | 13,951 / 27,481 / 27,904 | 13,769 / 27,275 / 28,059 | 13,933 / 27,415 / 28,194 | 17,796 / 29,076 / 32,149 | 15,792 / 27,459 / 29,940 |

Each run observed every configured worker ID claim work. There were no
duplicate accepted terminal results per step and no diagnostic
attempt/fence-attribution mismatches. Retry workloads completed with the
expected retry attempts. Stress-run per-process CPU/RSS, coordinator queue
depth, and claim-request latency were not exposed and remain unavailable. The
persisted claim-to-handler-start and handler-to-commit measurements do not
represent queue wait or request latency. These are descriptive local
measurements, not capacity guarantees or statistical significance claims.

## Process and recovery evidence

| Scenario | Result | Evidence boundary |
|---|---|---|
| Concurrent worker ownership and fencing | PASS | Stress invariants and PostgreSQL integration tests found no duplicate active ownership; stale attempt fences and old registration generations are rejected. |
| Handler-process crash and reclaim | PASS | The combined test killed a Python worker during a pure handler, observed lease loss and attempt history, reclaimed on a higher fence, rejected the stale result, and completed with the remaining Python worker. |
| Coordinator restart | PASS | Workers remained alive, re-registered without generation regression, and completed later workflows; persisted events and diagnostics remained available with no invented continuity. |
| Lost result acknowledgment / duplicate result | PASS | The process proxy dropped one acknowledgment and retried; one authoritative completion/result remained and the duplicate response was idempotent. |
| Duplicate diagnostic batch | PASS | The retry stored zero additional rows. |
| Cancellation and late completion | PASS | Cancellation became terminal, the running attempt did not commit a stale result, and timeline/explanation evidence matched the terminal state. |
| PostgreSQL outage during a running workflow | PASS | The disposable container was stopped/restarted while a Python pure handler was active; the coordinator/worker reconnected and recovered the workflow with attempt/fence history. |
| Worker registration/heartbeat/expiry/reconnect | PASS | The explicit Rust worker-process test passed 2/2; the combined test also verified Python registration expiry and replacement. The added process test dropped the registration acknowledgment after durable registration and verified idempotent retry/generation behavior. |
| OTLP collector outage | PASS | The durable workflow completed while the collector was unreachable; heartbeat, lease renewal, and bounded result submission continued. |
| Registration acknowledgment loss, claim response loss, and lease-renewal interruption | PASS | The real coordinator/worker process proxy injected each boundary. Claim and renewal recovery preserved attempts and advanced fences; stale results were rejected. |
| Diagnostic-upload loss | PASS | The process proxy dropped a diagnostic request after result completion; workflow/result authority remained unchanged. |
| Coordinator crash and database-session interruption during active claims | PASS | The process fault matrix restarted the coordinator and terminated its own PostgreSQL sessions while claims were active; reconnect and durable attempt evidence were verified. A separate durable Python workflow test stopped/restarted the disposable PostgreSQL container. |
| Pool-acquire timeout, slow query, row-lock contention, deadlock rollback, and transaction recovery | PASS | Six PostgreSQL resilience tests cover bounded pool acquisition, statement timeout, lock waits, deadlock abort, rollback/retry, and replacement-pool reads. Advisory-lock contention and retention concurrent with load were not separately profiled. |
| Graceful Python worker shutdown during OTLP outage/disconnect | PASS | A real child process exited code 0 in 517.315 ms; the test enforced a 1-second process-shutdown bound while the SDK shutdown request was 0.5 seconds. Rust OTLP queue/batch bounds were also tested; a separate Rust process shutdown duration under exporter outage was not measured. |
| Python worker heartbeat acknowledgment loss | PASS | A deterministic lost-request test showed the worker must resend the last unacknowledged sequence. It now advances the sequence only after a valid acknowledgment; the same sequence is accepted idempotently after an ambiguous response. Fatal heartbeat loss is also surfaced instead of returning a clean process exit. |

The liveness reproduction added process IDs, worker IDs, registration
generations, heartbeat/lease snapshots, attempt/fence identities, stage markers,
and sanitized per-run logs. An injected-delay failure identified Python worker
B as `EXPIRED` after coordinator restart; its process log showed OTLP connection
refusals followed by `Worker could not start: worker registration is no longer
current`. A below-normal-priority failure also recorded a Python worker exiting
with code 0 and an empty log.

Two deterministic worker-runtime regressions isolated correctness defects in
this failure mode. First, heartbeat sequence numbers advanced before a response
was acknowledged. If a request failed before the coordinator committed it, the
next request skipped a sequence and was rejected. The regression test failed
before the fix and now verifies the accepted sequence pattern `1, 1, 2` across
a lost request. Second, the main loop could observe the heartbeat stop event
before checking its fatal error and return successfully. A regression now
verifies that lease loss is surfaced as `WorkerLeaseLostError` and not a clean
worker exit. The historic process logs did not preserve the exact heartbeat
error code for every occurrence, so the report does not assign each old exit to
one branch.

After both fixes, the final combined-process campaign passed 30/30 standard
runs, 10/10 below-normal-priority runs, and 10/10 runs with a 50 ms delay on
proxied Python task requests. Each run used fresh isolated PostgreSQL state and
retained a sanitized log. Earlier exploratory batches are preserved as adverse
evidence: three of ten below-normal runs failed before the final sequence fix;
the first delayed batch passed five runs and failed on run 6 before the fix.
The final corrected-code repetitions showed no recurrence. This closes the
local technical liveness gate while keeping the earlier failures visible.

## PostgreSQL and correctness

The disposable server was PostgreSQL 18.6 with pgvector 0.8.7. Stress-run peak
connections ranged from 14 to 16 of the configured 100; peak active connections
ranged from 3 to 8. The 10-minute run grew the database by 25,018,368 bytes and
the diagnostic relation by 10,231,808 bytes. Those values include the stress
fixtures and rows created during the measured run and are not a long-term
storage forecast.

Focused evidence covered terminal-result uniqueness, concurrent claims,
generation/fencing rejection, duplicate acknowledgments, bounded retry
behavior, diagnostic/state separation, cancellation, attempt-preserving
reclaim, and effect outcome ambiguity. Remote Python handlers remain
allowlisted pure handlers. Execution is at least once; a retry can invoke a
handler more than once, and universal exactly-once side effects are not
claimed.

The added PostgreSQL restart test uses real Docker, real coordinator/worker
processes, and real PostgreSQL. The six `postgres_resilience` tests passed
against PostgreSQL 18.6/pgvector 0.8.7. They verified a saturated one-connection
test pool times out acquiring another connection and recovers after release,
statement timeout cancellation with connection reuse, row-lock waiting,
deadlock victim rollback and session reuse, failed transaction rollback and
retry, and committed-state visibility through a replacement pool. Separate
fault-process tests terminated coordinator database sessions and recovered
active work. The durable Python restart case stopped and restarted the
disposable server container. These cases do not establish behavior for every
network partition, failover topology, advisory-lock path, or retention under
concurrent load.

## Authentication, authorization, and trusted code

`docs/SECURITY.md` contains the route matrix. The workflow API and inspection
routes remain unauthenticated and rely on a loopback listener and trusted local
host; they are not a multi-tenant boundary. Worker APIs require the configured
shared bearer token plus active generation, attempt owner, and fencing
identity. The security tests cover missing, malformed, duplicate credentials,
malformed payloads, invalid IDs, oversized requests, stale generations,
stale fences, cross-workflow diagnostic references, and idempotent replays.
The shared token is not per-worker identity or role-based authorization.

Python execution accepts locally registered allowlisted handlers only. Workflow
JSON cannot import modules or run supplied Python code. A trusted handler still
runs with its process's OS privileges; this registry is not a sandbox. Network
isolation and protection from malicious explicitly trusted code are not
provided.

## Observability benchmark and overhead

The reproducible M4.5 benchmark was rerun inside the full acceptance harness
with the command:

```powershell
uv run python benchmarks/observability/run_baseline.py `
  --samples 30 --warmups 3 --concurrency 2 `
  --output target/observability-baseline.json
```

It compared the same simple three-step, deterministic LangGraph, and
deterministic RAG fixtures in disabled, local PostgreSQL diagnostics, and local
OTLP receiver modes. Each mode/workload used 3 excluded warmups and 30 measured
workflow samples, at concurrency 2, with identical workers and fixtures. Host
and software versions are listed above. Latencies are milliseconds and entries
are p50 / p95. The simple workflow step distribution has 90 samples (3 steps
per workflow). These are descriptive percentiles only; the harness makes no
statistical-significance claim.

| Workload | Disabled e2e | Local e2e | OTLP e2e | Disabled step | Local step | OTLP step |
|---|---:|---:|---:|---:|---:|---:|
| Simple | 231.254 / 286.837 | 289.181 / 324.957 | 279.048 / 341.846 | 0.064 / 0.131 | 0.070 / 0.132 | 0.069 / 0.127 |
| Agent | 130.523 / 164.669 | 145.917 / 211.410 | 145.658 / 223.979 | 2.884 / 4.884 | 2.973 / 4.366 | 3.571 / 4.823 |
| RAG | 143.844 / 227.920 | 146.507 / 205.353 | 149.470 / 222.823 | 7.671 / 10.217 | 7.541 / 9.920 | 9.561 / 15.377 |

Overhead is `(enabled - disabled) / disabled * 100`, calculated separately
for p50 and p95:

| Workload | Local e2e | OTLP e2e | Local step | OTLP step |
|---|---:|---:|---:|---:|
| Simple | +25.05% / +13.29% | +20.67% / +19.18% | +8.39% / +0.88% | +6.83% / -2.80% |
| Agent | +11.79% / +28.38% | +11.59% / +36.02% | +3.11% / -10.61% | +23.85% / -1.24% |
| RAG | +1.85% / -9.90% | +3.91% / -2.24% | -1.69% / -2.91% | +24.64% / +50.50% |

Table entries are p50 / p95 overhead percentages using
`(enabled - disabled) / disabled * 100`. Negative differences and workload
variability are expected in this small local sample; they are not evidence that
telemetry improves performance or proof of statistical significance. Timeline,
trace, step-attempt-to-commit, and per-workload variation are retained in the
raw JSON at `target/observability-baseline.json` (ignored build artifact).

| Mode | Diagnostic rows | Diagnostic relation growth |
|---|---:|---:|
| Disabled | 0 | 0 B |
| Local | 627 | 507,904 B |
| OTLP | 627 | 524,288 B |

The local OTLP receiver accepted 39 gRPC batches and 624 spans, with zero
receiver-reported failures and zero sensitive-payload hits. These are receiver
observations, not exporter SDK failure counters. Exporter failures, queue
depth, and dropped-span counters were not exposed and remain unavailable.
CPU/RSS and total host memory were unavailable (`psutil` was not installed).

## Telemetry resource bounds and failure isolation

Rust coordinator/worker configuration bounds the batch queue to 16–16,384
spans, batch size to 1–queue capacity, and exporter request timeout to 1–30
seconds. Defaults are queue 2,048, batch 512, timeout 3 seconds. The pinned
Rust SDK uses a bounded batch queue and its `force_flush` wait is bounded to 5
seconds. Python worker configuration bounds queue to 16–16,384, batch size to
1–queue, and timeout to 0.1–30 seconds with the same 2,048/512/3 defaults;
Python wraps flush in an async timeout. No unbounded retry backlog is
configured. Rust and Python resource-bound tests pass. OTLP failure isolation
passed in real workflow processes. Python shutdown now gives the caller one
bounded deadline and runs blocking SDK flush/shutdown calls on daemon threads;
the caller proceeds to provider shutdown even if flush has not returned. A
blocked SDK call may outlive the caller deadline on its daemon thread, but it
does not hold process exit open.

The focused Python shutdown tests passed 6/6. The measured healthy local
receiver shutdown was 4.890 ms. With an unreachable receiver, shutdown was
508.796 ms against a 500 ms requested budget; during receiver disconnect under
export queue pressure it was 523.911 ms. An independent Python worker child
exited with code 0 after 517.315 ms under the same bounded outage condition.
The tests allow up to 1 second for the caller in those outage cases, accounting
for scheduling overhead. Queue depth, pending spans, and exporter drop counts
remain unavailable. Rust queue/batch bounds passed the selected OTLP tests,
but no Rust process-level outage-shutdown duration was measured.

## Throughput scaling investigation

The retained 10/50/100-concurrency stress result (1.685/1.759/1.798
workflows/s) used different completed-work counts and was not a matched-size
comparison. The controlled profile reran 300 workflows at each concurrency
with the same 2 Rust workers, 2 Python workers, per-worker concurrency 1,
seed `46_2026`, diagnostics enabled, OTLP disabled, and 3 warmups per each of
the six workloads:

| Client concurrency | Workflows | Throughput | Median of six workload p50s | Median of six workload p95s |
|---:|---:|---:|---:|---:|
| 10 | 300 | 1.741 workflows/s | 1,066.9 ms | 3,308 ms |
| 50 | 300 | 1.872 workflows/s | 13,147 ms | 24,064 ms |
| 100 | 300 | 1.823 workflows/s | 26,567 ms | 51,022 ms |

The latency columns are the median of per-workload percentile summaries; they
are not pooled workflow percentiles. The profile shows the client-concurrency
increase does not raise throughput proportionally and sharply raises latency.
It does not isolate whether the closed-loop client, worker scheduling, or
coordinator work causes the latency growth. The client waits for each submitted
`asyncio.gather` batch before submitting the next and polls workflow state at
50 ms intervals, so harness pacing is a confirmed contributor candidate, not
a quantified root cause.

At fixed client concurrency 50, changing one worker-capacity variable at a
time produced:

| Profile change | Python processes | Per-worker task concurrency | Throughput | Change vs. 2 Python / concurrency 1 |
|---|---:|---:|---:|---:|
| Baseline | 2 | 1 | 1.872 workflows/s | — |
| More Python processes | 3 | 1 | 2.580 workflows/s | +37.8% |
| More Python processes | 4 | 1 | 3.180 workflows/s | +69.9% |
| More slots per worker | 2 | 2 | 3.015 workflows/s | +61.0% |
| More slots per worker | 2 | 4 | 4.256 workflows/s | +127.3% |

All these profiles used the same 300-workflow fixture mix, seed, Rust worker
count (2), and warmup rule; each passed its workflow and attribution invariants.
They show that the measured Python-heavy workload is sensitive to available
worker processes and slots. They do not prove a universal platform limit or
exclude client, coordinator, or PostgreSQL costs. No optimization was made.

Evidence-ranked bottleneck assessment:

1. **Python worker capacity sensitivity — strongest measured contributor.** At
   client concurrency 50, four Python processes delivered 69.9% more throughput
   than two; four execution slots per worker delivered 127.3% more than one.
   These are workload-specific capacity experiments, not proof of a single
   system-wide ceiling.
2. **Closed-loop client pacing — confirmed harness behavior, unquantified
   effect.** The client waits for each `asyncio.gather` batch and polls at 50 ms.
   This can limit how quickly work is replenished, but no open-loop comparison
   was run.
3. **Coordinator scheduling and PostgreSQL — not established as the limiting
   factor.** Sampled connections stayed below the pool/server limits, and
   persisted claim-to-handler p50 was 17.6–30.7 ms. Query/transaction timings
   and global queue depth are unavailable, so neither can be ruled in or out.

The benchmark requires at least two workers of each language, so one- and
two-total-worker profiles are unavailable. Diagnostics are fixed on in these
scaling profiles; worker poll and SQL pool settings are not exposed as profile
variables. Sampled client-concurrency runs peaked at 14–17 total and 3–6 active
PostgreSQL connections against a pool size of 32 and server limit of 100; this
does not establish query latency or rule out transaction contention.

For the 300-workflow profiles at concurrency 10/50/100, total database growth
was 7,806,976 / 7,487,488 / 7,512,064 bytes and diagnostic-relation growth was
2,949,120 / 2,965,504 / 2,875,392 bytes. These are sample-run deltas, not
storage forecasts. Per-process CPU/RSS remained unavailable because `psutil`
was absent. Reproduce with:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass `
  -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunScalingProfile
pwsh -NoProfile -ExecutionPolicy Bypass `
  -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunCapacityProfile
```

Raw profiles are written below ignored `target/distributed/`.

## Metrics that remain unavailable

| Metric | Evidence review | Status |
|---|---|---|
| Queue-wait duration | No authoritative timestamp marks workflow eligibility/enqueue time. Claim-to-handler-start is a separate persisted interval and is not substituted. | Unavailable |
| Result-submission latency | Submission-start is not persisted; completion time does not establish it. | Unavailable |
| Global workflow rate | No global time-window aggregate endpoint or durable counter exists. Harness throughput describes only its own completed sample window. | Unavailable |
| Queue depth / claim-request latency | No coordinator queue depth or request start/end boundary is exposed. | Unavailable |
| OTLP queue depth / dropped spans | Configured SDKs do not expose counters through this integration. | Unavailable |
| Per-process CPU/RSS | `psutil` is unavailable in this environment. | Unavailable |

No missing operational metric was inferred from unrelated timestamps.

## Dependency and artifact checks

`uv audit --locked` exited 1 and reported 8 records in 122 packages, covering
four unique advisories for locked `chromadb==1.5.9`: `PYSEC-2026-311`,
`PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`. The audit listed
no fix versions. Current OSV records mark 1.5.9 as last affected for the
three scope/code-injection advisories documented at [PYSEC-2026-3813](https://osv.dev/vulnerability/PYSEC-2026-3813),
[PYSEC-2026-3814](https://osv.dev/vulnerability/PYSEC-2026-3814), and
[PYSEC-2026-3815](https://osv.dev/vulnerability/PYSEC-2026-3815); the audit
also lists no fix for [PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311).
The vulnerable feature is not considered safe merely because it is optional.

A fresh `agentrix-0.1.0-py3-none-any.whl` (165,495 bytes) was installed into a
clean Python 3.12 environment: import, CLI help, and `uv pip check` passed, and
Chroma was absent. A second clean environment installed the `otel,qdrant`
extras; imports and `uv pip check` passed and Chroma remained absent. The
`chroma` and `rag` extras still intentionally include Chroma and remain under
the security blocker. Core and non-Chroma extra isolation is not a remediation
for those extras.

Optimized release binaries built successfully:

| Artifact | Size |
|---|---:|
| `agentrix-coordinator.exe` | 10,511,360 B |
| `agentrix-worker.exe` | 6,378,888 B |
| Python wheel | 165,495 B |

Both optimized Rust executables were copied into a fresh
`target/m46-artifacts/clean-bin` directory and exercised from those copied
paths: the release coordinator passed the real PostgreSQL restart/recovery
process test, and the release worker passed both Rust worker-process
acceptance tests. The Python durable client ran against the release
coordinator. The Python wheel was installed in clean core and optional-extra
virtual environments. No package was published.

## Regression and explicit test counts

The final full disposable-database run used
`pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunFullAcceptance -RunM461DatabaseAcceptance`.
The first invocation stopped at Ruff after a lint finding; the generic type
style/import was corrected, focused telemetry tests passed, and this full
command then completed with exit code 0. A standalone
`cargo test --locked --workspace` attempt before starting the runner failed because the required
test DSN was absent; the same command passed inside the runner with its
isolated PostgreSQL 18.6/pgvector 0.8.7 database. Final results were:

| Command / suite | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS |
| `cargo test --locked --workspace` | 142 passed, 10 ignored, 0 failed; all 10 ignored process cases were then explicitly run and passed |
| Explicit ignored Rust `worker_process_acceptance` | 2 passed, 0 failed |
| Explicit process fault matrix | 8 passed, 0 failed |
| PostgreSQL resilience matrix | 6 passed, 0 failed; included again in full workspace run |
| PostgreSQL diagnostic retention integration | 1 passed |
| Rust `worker_http` and remote integration tests | 12 passed, including request bounds, fencing, attribution, and retention |
| Selected Rust OTLP queue-bound tests | 2 passed (coordinator and worker) |
| `cargo build --locked --workspace --release` | PASS |
| `uv sync --locked --all-packages --all-extras` | PASS: 124 resolved, 121 checked |
| `uv run ruff check .` and `uv run ruff format --check .` | PASS |
| `uv run mypy packages/python-sdk/src` | PASS: 95 source files |
| Python durable E2E module | 12 passed, 0 skipped |
| Full `uv run pytest` with runner-provided isolated database URLs | 415 passed, 0 skipped |
| `test_disposable_postgres_restart_recovers_active_python_workflow` | PASS: 1 real-process interruption/recovery test |
| Combined-process acceptance after heartbeat fixes | 30/30 standard, 10/10 below-normal-priority, and 10/10 with 50 ms proxied task delay; 0 failures |
| Earlier exploratory liveness batches | Before the final heartbeat sequence fix: 3 failures in 10 below-normal-priority runs; first delayed batch 5 passed then run 6 failed. Logs and reproduction notes are retained under ignored `target/distributed/m46-liveness/`. |
| Worker heartbeat regressions | PASS: fatal lease loss propagates; lost pre-commit heartbeat request reuses the sequence until acknowledged |
| `test_m45_otlp_failure_isolation` | PASS: real process, unreachable collector |
| Observability benchmark | PASS: 30 samples/workload/mode, 3 warmups excluded; raw JSON at `target/observability-baseline.json` |
| Telemetry shutdown | 6 passed; healthy, unreachable, disconnect/queue-pressure, and child-process shutdown measured |
| Security diagnostic redaction regression | 1 passed against PostgreSQL; synthetic token absent from persisted label fields/trace response |
| `git diff --check` | PASS after code changes; rerun after documentation edits |
| `uv audit --locked` | EXIT 1: 8 advisory records, 4 unique Chroma advisory IDs; no fix versions |

The full local checks and final repeated liveness matrix passed on the corrected
code. M4.6 is technically accepted locally. The exact heartbeat error response
from each historic failure is unavailable, and earlier failed runs remain
visible in the sanitized artifacts; the deterministic regressions reproduce
the sequence-gap and clean-exit defects implicated by the process evidence.
Release-security approval remains blocked by Chroma. Hosted CI is unverified,
and production readiness is not assessed.
