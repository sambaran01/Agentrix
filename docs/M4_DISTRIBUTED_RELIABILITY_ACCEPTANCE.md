# M4.6 Distributed Reliability Acceptance

**Evidence date: 2026-10-25.** This report records local evidence from this
Windows host. It does not claim hosted CI or production readiness.

## Gate verdicts

| Gate | Verdict | Evidence and limitation |
|---|---|---|
| M4.6 technical acceptance | **NOT ACCEPTED LOCALLY** | Stress profiles, the exercised process scenarios, PostgreSQL restart/recovery, focused invariants, release process smoke checks, and local regression passed. The requested crash/database fault matrix is not complete: registration-time interruption, lease-renewal interruption, diagnostic-upload loss, graceful shutdown under export failure, pool exhaustion, slow-query behavior, and transaction-contention behavior were not exercised. One earlier combined-process run failed a late worker-liveness assertion; twelve later consecutive runs passed after the assertion was improved, but the first failure's exiting process and cause were not captured. These evidence gaps prevent an acceptance claim. |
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
| Duplicate diagnostic batch | PASS | The retry stored zero additional rows. A separate lost-diagnostic-upload fault was not injected. |
| Cancellation and late completion | PASS | Cancellation became terminal, the running attempt did not commit a stale result, and timeline/explanation evidence matched the terminal state. |
| PostgreSQL outage during a running workflow | PASS | The disposable container was stopped/restarted while a Python pure handler was active; the coordinator/worker reconnected and recovered the workflow with attempt/fence history. |
| Worker registration/heartbeat/expiry/reconnect | PASS | The explicit Rust worker-process test passed 2/2; the combined test also verified Python registration expiry and replacement. A process kill at the exact registration request boundary was not injected. |
| OTLP collector outage | PASS | The durable workflow completed while the collector was unreachable; heartbeat, lease renewal, and bounded result submission continued. |
| Registration-time, claim-time, and lease-renewal interruption | NOT TESTED | No deterministic fault was injected at each individual boundary. |
| Diagnostic-upload loss and graceful coordinator shutdown during a transaction | NOT TESTED | Duplicate upload and coordinator restart were tested, but not these exact fault points. |
| Connection-pool exhaustion, deliberately slow queries, transaction contention, advisory-lock contention, and retention concurrent with load | NOT TESTED | Stress measured connection use under ordinary profile load; it did not force these database failure modes. |

One earlier run failed a late combined-test worker-liveness assertion after
workflow scenarios had completed. That version of the assertion did not report
the process identity or exit code. The retained sanitized worker log contained
only the expected unreachable-collector export error, which also appeared in
successful runs. After improving the assertion to include process identity,
exit codes, and sanitized log tails, twelve consecutive combined-process
re-runs passed. The first exit remains unexplained; no root cause is claimed.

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
processes, and real PostgreSQL. It passed, but this run did not exhaust the SQL
pool or induce slow-query/transaction-contention faults. Pool/statement
timeouts and bounded acquisition are configured in the existing persistence
layer; runtime behavior under exhaustion remains unverified.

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

The reproducible M4.5 benchmark was run with the command:

```powershell
uv run python benchmarks/observability/run_baseline.py `
  --samples 30 --warmups 3 --concurrency 2 `
  --output target/observability-baseline.json
```

It compared the same simple three-step, deterministic LangGraph, and
deterministic RAG fixtures in disabled, local PostgreSQL diagnostics, and local
OTLP receiver modes. Each mode/workload used 3 excluded warmups and 30 measured
workflow samples. Latencies are milliseconds; e2e and step execution are p50 /
p95. The simple workflow step distribution has 90 samples (3 steps per
workflow).

| Workload | Disabled e2e | Local e2e | OTLP e2e | Disabled step | Local step | OTLP step |
|---|---:|---:|---:|---:|---:|---:|
| Simple | 286.50 / 345.11 | 294.73 / 393.78 | 284.68 / 329.82 | 0.1041 / 0.2388 | 0.1012 / 0.2383 | 0.0939 / 0.1767 |
| Agent | 178.38 / 241.49 | 156.52 / 244.27 | 168.61 / 235.39 | 6.0123 / 9.5528 | 6.0354 / 7.4536 | 7.1312 / 10.3823 |
| RAG | 162.85 / 233.21 | 222.61 / 239.09 | 176.12 / 243.59 | 15.6885 / 24.5797 | 17.7962 / 21.4699 | 19.3016 / 27.3856 |

Overhead is `(enabled - disabled) / disabled * 100`, calculated separately
for p50 and p95:

| Workload | Local e2e | OTLP e2e | Local step | OTLP step |
|---|---:|---:|---:|---:|
| Simple | +2.87% / +14.10% | -0.64% / -4.43% | -2.79% / -0.21% | -9.75% / -26.01% |
| Agent | -12.25% / +1.15% | -5.47% / -2.53% | +0.38% / -21.97% | +18.61% / +8.68% |
| RAG | +36.69% / +2.52% | +8.15% / +4.45% | +13.44% / -12.65% | +23.03% / +11.42% |

Table entries are p50 / p95 overhead. With 30 samples, substantial observed
variability, and some negative comparisons, treat these as descriptive only;
they do not establish statistical significance. Timeline/trace query p50/p95
and attempt-start-to-commit distributions are present in the raw JSON.

| Mode | Diagnostic rows | Diagnostic relation growth |
|---|---:|---:|
| Disabled | 0 | 0 B |
| Local | 627 | 499,712 B |
| OTLP | 627 | 499,712 B |

The local OTLP receiver accepted 39 gRPC batches and 624 spans, with zero
receiver failures and zero sensitive-payload hits. Exporter SDK failure
counters, queue depth, and dropped-span counters were not exposed and remain
unavailable. CPU/RSS and total memory were not measured.

## Telemetry resource bounds and failure isolation

Rust coordinator/worker configuration bounds the batch queue to 16–16,384
spans, batch size to 1–queue capacity, and exporter request timeout to 1–30
seconds. Defaults are queue 2,048, batch 512, timeout 3 seconds. The pinned
Rust SDK uses a bounded batch queue and its `force_flush` wait is bounded to 5
seconds. Python worker configuration bounds queue to 16–16,384, batch size to
1–queue, and timeout to 0.1–30 seconds with the same 2,048/512/3 defaults;
Python wraps flush in an async timeout. No unbounded retry backlog is
configured. Rust and Python resource-bound tests pass. OTLP failure isolation
passed in real workflow processes.

The stress harness terminates child processes after the benchmark with bounded
wait/kill cleanup. A dedicated graceful application shutdown test under an
unreachable OTLP endpoint was not run, so this report does not claim an
end-to-end measured shutdown duration. SDK queue/drop counters are not
available through the configured integrations.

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
no fix versions. Current advisory records identify 1.5.9 as affected for the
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

The last full disposable-database run reported:

| Command / suite | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS |
| `cargo test --locked --workspace` | 146 passed, 2 ignored, 0 failed |
| Explicit ignored Rust `worker_process_acceptance` | 2 passed, 0 failed |
| PostgreSQL diagnostic retention integration | 1 passed |
| Rust `worker_http` and remote integration tests | 12 total passed, including request size and cross-workflow checks |
| `cargo build --locked --workspace --release` | PASS |
| `uv sync --locked --all-packages --all-extras` | PASS: 124 resolved, 121 checked |
| `uv run ruff check .` and `uv run ruff format --check .` | PASS |
| `uv run mypy packages/python-sdk/src` | PASS: 95 source files |
| Python durable E2E module | 12 passed, 0 skipped |
| Full `uv run pytest` with all three database URLs | 405 passed, 0 skipped |
| `test_disposable_postgres_restart_recovers_active_python_workflow` | PASS: 1 real-process interruption/recovery test |
| `test_m45_combined_multi_worker_acceptance` | 1 pass per successful run; one earlier untriaged liveness failure, then twelve consecutive passes |
| `test_m45_otlp_failure_isolation` | PASS: real process, unreachable collector |
| Observability benchmark | PASS: 30 samples/workload/mode, 3 warmups excluded |
| `git diff --check` | PASS after final documentation changes |
| `uv audit --locked` | EXIT 1: 8 advisory records, 4 unique Chroma advisory IDs; no fix versions |

No check was counted as passed solely because it was skipped. The complete
failure matrix described above still has explicit untested boundaries; this
is why the technical gate remains not accepted locally despite passing load
profiles and exercised regressions.
