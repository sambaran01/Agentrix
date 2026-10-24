# M4 Observability Acceptance (M4.5)

**Status: M4.5 technically accepted locally.** The 2026-10-24 M4.5.3 section
below is a historical run record. Follow-up M4.6 measurements and the current
local technical-acceptance gate are recorded in
[`M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`](M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md).
Release-security approval remains blocked by the four unresolved Chroma
advisories. Hosted CI and production readiness are separate and remain
unverified. No risk acceptance is granted.

## M4.5.3 final local acceptance (2026-10-24)

### PostgreSQL recovery and isolation

The Windows service `postgresql-x64-18` remained running and untouched on its
existing port 5432. Its `postgres` credentials were not available, so no host
database was created or modified. The native task-owned PostgreSQL 18.6 cluster
log records the startup failure:

```text
could not bind IPv6 address "::1": Permission denied
could not bind IPv4 address "127.0.0.1": Permission denied
WARNING: could not create listen socket for "localhost"
FATAL: could not create any TCP/IP sockets
```

The failed log does not record its port or complete launch command. A later
`postmaster.opts` snapshot contained `-h 127.0.0.1 -p 55432`, but that does not
prove those were the failed launch options. The disposable cluster config had
no active `listen_addresses` or `port` overrides. The host service config had
`listen_addresses='*'`, `port=5432`, and SCRAM authentication rules; its
listener was confirmed on IPv4 and IPv6, but read-only `psql` access failed
because no password was supplied. At diagnosis time the host service owned
5432; 55432–55435 were free, and later socket probes could bind loopback. No
port collision or Windows exclusion was established as the cause. The exact
root cause remains undetermined; the recorded Windows `Permission denied` is
the evidence, not a diagnosis.

Acceptance used a disposable `pgvector/pgvector:pg18-trixie` container with
PostgreSQL 18.6 and pgvector 0.8.7, published only on `127.0.0.1:55433`. The
database was `agentrix_test_m45-20261024`; `AGENTRIX_TEST_DATABASE_URL`,
`AGENTRIX_DURABLE_TEST_DATABASE_URL`, and `AGENTRIX_PGVECTOR_TEST_DSN` pointed
only to it. PostgreSQL `vector` extension creation and database-gated tests
passed. The disposable container was removed after the measurements. The
task-owned cluster directory contains no remaining pgpass/password file; no
unrelated credential was read or changed. Existing untracked `.agentrix/`,
`docs/superpowers/`, and `tasks/` content was preserved.

### Reproducible acceptance commands

With a disposable loopback PostgreSQL database named `agentrix_test` or
`agentrix_test_*`, the existing suite entry point is:

```powershell
pwsh -ExecutionPolicy Bypass -File scripts/run_m45_local_acceptance.ps1
```

It sets `AGENTRIX_TEST_DATABASE_URL` from
`AGENTRIX_DURABLE_TEST_DATABASE_URL`, runs the locked Rust/Python checks,
explicitly executes the ignored Rust process tests and retention test, the
Python durable and combined-process tests, the OTLP outage test, and the
benchmark. The benchmark can also be reproduced directly:

```powershell
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL = 'postgres://postgres@127.0.0.1:55433/agentrix_test_m45-20261024'
uv run python benchmarks/observability/run_baseline.py --samples 30 --warmups 3 --concurrency 2 --output target/observability-baseline.json
```

The benchmark uses one coordinator, one Rust worker, and two Python worker
processes at concurrency 2 for each mode. Each workload gets 3 warmups excluded
from statistics and 30 measured workflows. It runs the same deterministic
workflow fixtures (seed 452026) in disabled, local PostgreSQL diagnostics, and
local OTLP receiver modes. The OTLP mode uses a local gRPC receiver; it makes no
external LLM/API calls. The JSON report also includes means, standard
deviations, and coefficients of variation. The combined suite waits for all
four processes to be alive and all three worker registrations active before
workflow submission. Its process logs pass through secret redaction.

### Combined process acceptance scenarios

The combined test passed after the final registry fix: **1 passed in 62.56 s**.
It uses real coordinator, Rust worker, two separate Python worker processes,
and one isolated PostgreSQL database.

| Requirement | Required evidence | M4.5.3 result |
|---|---|---|
| Mixed Rust/Python workflow | Concurrent real processes, four persisted step results, worker and trace attribution | PASS. Rust pure step, Python pure step, LangGraph, and LangChain completed; persisted attempts and diagnostic spans matched the actual workers. |
| LangGraph node spans | Persisted correlated spans | PASS. Node spans were attributed to the LangGraph attempt and worker. |
| LangChain callback spans | Persisted correlated spans | PASS. Chain callback spans were attributed to the LangChain attempt and worker. |
| RAG diagnostics | Real distributed retrieval, injected fault, citations, evaluation and attempt identity | PASS. Deterministic answer/citation and abstention validated; retrieval fault evidence, `evaluate_context`, `validate_citations`, and per-attempt evaluation diagnostics persisted. |
| Python worker concurrency | Both workers execute simultaneously without duplicate active attempt ownership | PASS. Two concurrent workflows had distinct active owners; both Python worker IDs returned results and traces remained correctly attributed. |
| Python worker crash/recovery | Attempt history, lease expiry, reclaim, fencing and stale result rejection | PASS. Killed active handler; second attempt used a higher fence, old attempt showed lease loss, stale submission returned HTTP 409, replacement worker recovered the result and the timeline was reconstructable. |
| Coordinator restart | Workers remain running, reconnect and continue; persisted timeline remains truthful | PASS. Rust/Python workers re-registered without generation regression, a post-restart workflow completed, durable event sequence/timestamps were unchanged, and diagnostic receipt timestamps remained unknown rather than fabricated. |
| Duplicate result submission | Lost acknowledgment, idempotent acknowledgment, one authoritative event/result, diagnostic deduplication | PASS. Proxy lost an acknowledgment and retried; one completion event/result persisted and duplicate diagnostic batches added zero rows. |
| Cancellation | Terminal state, cooperative handler, no output/stale commit, timeline and explanation | PASS. Workflow and attempt were `CANCELLED`, no output was committed, and timeline/explanation carried cancellation evidence. |
| OTLP failure isolation | Unreachable collector while durable execution continues | PASS. Collector failure did not block workflow completion, worker heartbeat, lease renewal, or bounded result submission. Standalone outage test also passed (1 passed in 10.46 s). |
| Sensitive-data protection | PostgreSQL, timeline/trace API, CLI, process logs and OTLP | PASS. Synthetic marker absent from diagnostic rows, timeline/trace CLI, and process logs; OTLP receiver recorded zero sensitive-payload hits. |
| Retention | Expired diagnostic rows removed; current diagnostics and authoritative/effect evidence remain | PASS. Combined PostgreSQL retention checks and explicit Rust retention integration test passed (1 passed); workflow events and external-effect evidence remained. |
| Dependency audit | Exact locked audit status | BLOCKED FOR RELEASE SECURITY. `uv audit --locked` exited 1 with 8 records representing 4 unique Chroma advisories; no fixed versions. No exception or risk acceptance was added. |

### Observability benchmark results

Host: Windows 11 build 26300, 12th Gen Intel Core i5-1235U, 12 logical CPUs,
8,301,043,712 bytes installed RAM; Python 3.12.10; Rust/Cargo 1.99.0; PostgreSQL
18.6 (Debian container); pgvector 0.8.7. The benchmark's `psutil` dependency was
unavailable, so worker CPU and RSS were not measured. The raw local artifact is
`target/observability-baseline.json`. All latencies below are milliseconds;
each cell is p50/p95. Workflow/query measurements have 30 samples per workload
and mode; simple workflow step measurements have 90 samples because each
workflow has three steps. Other step measurements have 30 samples.

| Mode | Workload | Workflow end-to-end | Step execution | Attempt start to commit | Timeline query | Trace query |
|---|---|---:|---:|---:|---:|---:|
| Disabled | Simple | 398.67 / 475.10 | 0.16 / 0.24 | 28.75 / 41.23 | 23.61 / 34.59 | 19.68 / 41.62 |
| Disabled | Agent | 210.16 / 251.36 | 7.81 / 11.46 | 39.61 / 63.66 | 18.03 / 27.31 | 16.25 / 35.34 |
| Disabled | RAG | 201.30 / 252.62 | 17.88 / 31.12 | 46.46 / 62.17 | 20.91 / 28.58 | 22.54 / 43.10 |
| Local | Simple | 467.19 / 565.77 | 0.19 / 0.29 | 31.35 / 49.94 | 24.20 / 38.33 | 20.02 / 43.69 |
| Local | Agent | 182.57 / 273.62 | 8.64 / 11.67 | 39.13 / 52.28 | 21.83 / 30.06 | 25.07 / 63.25 |
| Local | RAG | 216.38 / 292.65 | 20.59 / 29.60 | 49.43 / 65.36 | 15.58 / 25.74 | 17.83 / 37.15 |
| OTLP | Simple | 412.11 / 516.48 | 0.16 / 0.27 | 31.04 / 46.30 | 26.57 / 38.24 | 21.73 / 48.45 |
| OTLP | Agent | 184.14 / 256.93 | 9.87 / 15.54 | 43.96 / 59.68 | 21.62 / 33.39 | 25.62 / 41.31 |
| OTLP | RAG | 227.60 / 282.13 | 23.60 / 30.09 | 53.55 / 63.23 | 20.03 / 31.18 | 24.91 / 57.47 |

Overhead is calculated against disabled mode with `(enabled - disabled) / disabled × 100`.
These are descriptive comparisons only; the sample size and variability do not
support a statistical significance claim. Workflow-latency coefficient of
variation ranged from 12.5% to 20.9%; step-execution variation ranged from
20.1% to 42.2%. Each cell is p50/p95 overhead percent.

| Mode | Workload | Workflow end-to-end overhead | Step execution overhead |
|---|---|---:|---:|
| Local | Simple | +17.19% / +19.09% | +21.40% / +20.86% |
| Local | Agent | -13.13% / +8.85% | +10.68% / +1.86% |
| Local | RAG | +7.49% / +15.85% | +15.16% / -4.90% |
| OTLP | Simple | +3.37% / +8.71% | -0.66% / +14.78% |
| OTLP | Agent | -12.38% / +2.21% | +26.35% / +35.62% |
| OTLP | RAG | +13.06% / +11.68% | +32.01% / -3.34% |

Diagnostic relation growth was 0 bytes with 0 rows in disabled mode, 475,136
bytes with 627 diagnostic rows in local mode, and 524,288 bytes with 627 rows
in OTLP mode. The OTLP receiver accepted 39 gRPC batches containing 619 spans;
there were 0 receiver failures and 0 sensitive payload hits. HTTP exports were
not used by the workers in this run. Exporter-side failure counts, queue depth,
and dropped-span counts are not exposed by the configured SDKs and remain
unavailable. Worker CPU and RSS are likewise unavailable because `psutil` was
not installed.

### Telemetry resource bounds and metrics limitations

Python OTLP bounds are queue 16–16,384, batch 1–queue, timeout 0.1–30 seconds;
Rust OTLP bounds are queue 16–16,384, batch 1–queue, timeout 1–30 seconds.
Defaults are queue 2,048, batch 512, and a 3-second export timeout. The SDKs
use bounded batch queues; no separate unbounded retry backlog is configured.
The test-enabled runs used queue 64, batch 16, and 1–2 second export timeouts.
Rust resource-bound tests passed for coordinator and worker. Export failure is
isolated from workflow state. Python shutdown wraps `force_flush` in its
configured timeout; Rust exports use the configured exporter request timeout.
Benchmark process cleanup uses an 8-second graceful wait and a 5-second kill
fallback; all processes were cleaned up. SDK queue/drop and exporter failure
counters cannot be reported because the SDKs do not expose them here.

Metric gaps were checked against persisted evidence and remain explicitly
unavailable where boundaries are not stored:

| Metric | Evidence inspection | Status |
|---|---|---|
| Queue-wait duration | `started_at` and `handler_started_at` do not mark when a workflow became eligible to run | Unavailable; no inference from unrelated timestamps. |
| Result-submission latency | No persisted submission-start timestamp exists | Unavailable; workflow completion timestamps cannot establish it. |
| Diagnostic-ingestion latency | No persisted client submission-start boundary exists | Unavailable. |
| Global workflow-rate metrics | No global time-window aggregate endpoint or stored counter exists | Unavailable; no metrics subsystem redesign. |

`uv audit --locked` exited 1: eight records across `PYSEC-2026-311` /
`CVE-2026-45829`, `PYSEC-2026-3813` / `CVE-2026-45830`, `PYSEC-2026-3814` /
`CVE-2026-45833`, and `PYSEC-2026-3815` / `CVE-2026-45831`. This remains a
release-security blocker, independent of local M4.5 technical acceptance.

### Regression verification

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS |
| `cargo test --locked --workspace` | PASS: 145 passed, 2 ignored, 0 failed. |
| Explicit ignored Rust `worker_process_acceptance` | PASS: 2 independent-process tests. |
| Explicit PostgreSQL diagnostic retention integration test | PASS: 1 test. |
| `cargo build --locked --workspace` and OTLP builds | PASS. |
| Rust coordinator and worker OTLP resource-bound tests | PASS: 1 test each. |
| `uv sync --locked --all-packages --all-extras` | PASS: 124 resolved, 121 checked. |
| `uv run ruff check .` / `uv run ruff format --check .` | PASS: 169 files formatted. |
| `uv run mypy packages/python-sdk/src` | PASS: 95 source files. |
| `uv run pytest` with PostgreSQL/pgvector URLs configured | PASS: 395 passed, 0 skipped. |
| `tests/test_durable_e2e.py` | PASS: 11 passed, including durable acceptance, combined process scenarios, and OTLP outage. |
| `git diff --check` | PASS after documentation update. |
| `uv audit --locked` | EXIT 1: 8 records, 4 Chroma advisories, no fix versions; no exception or risk acceptance. |
| Hosted CI | NOT VERIFIED. |

Local technical acceptance does not grant release-security approval, hosted CI
verification, or production readiness. Worker drain/resume remains deferred
because safe durable claim-pausing is not implemented. M4.6 remains not started.

## Gap-to-code mapping

| Gap | Implementation | Evidence / remaining limit |
|---|---|---|
| Optional OpenTelemetry and OTLP | Rust `logging.rs`, worker `main.rs`, Python `agentrix.telemetry` | Rust/Python feature tests and PostgreSQL-backed coordinator/Python-worker workflows with an unreachable local collector pass. A Rust workflow also exported an OTLP HTTP protobuf batch to a local protocol receiver; a full OpenTelemetry Collector pipeline remains unverified. |
| LangGraph node spans | LangGraph callback integration and worker diagnostic recorder | Local and independent Python-worker RAG tests assert node span and ancestry; unmanaged graph operations remain invisible. |
| LangChain callback spans | `DiagnosticCallbackHandler` | Callback tests cover runnable/chain/model/tool/retriever and managed-boundary dedup; independent Python-worker/PostgreSQL acceptance verifies persisted chain spans retain attempt and worker attribution. External provider behavior is not exercised. |
| Trace completeness/dedup | Versioned diagnostic protocol, attempt-root completeness rules, event ID/sequence idempotency | PostgreSQL integration covers exact duplicate and conflicting duplicate submissions. Completeness is scoped to declared instrumentation, not universal coverage. |
| Retention | Additive migration `0007_diagnostic_retention.sql`, bounded janitor | PostgreSQL tests verify old diagnostics removed while authoritative workflow events remain. No database-wide quota is provided. |
| Worker inspection | Authenticated worker APIs + durable SDK/CLI | Registration identity, capabilities, lease and active-attempt count available. Drain/resume withheld: no durable claim-pause state exists. |
| Metrics and explanations | Workflow metrics query and evidence-based explain service | DB-backed route tests and SDK tests; unavailable timing remains null; global time-windowed metrics are not implemented. |
| Mixed worker acceptance | `test_m45_combined_multi_worker_acceptance` | PostgreSQL-backed three-worker process suite passed with all A–J scenarios; see M4.5.3 run table above. |
| Performance baseline | `benchmarks/observability/run_baseline.py` | Reproducible disabled/local/OTLP results and p50/p95 values are recorded above and emitted to `target/observability-baseline.json`. |
| Locked dependency installation | `uv.lock`, Rust `Cargo.lock` | Locked sync, Rust locked build/tests, and clean core/OTEL wheel installs pass. Security audit status is tracked separately. |

## Data and trace semantics

`workflow_events`, step attempts, leases and effect evidence are authoritative.
Diagnostic spans live in a separate table and cannot mutate workflow state.
Authenticated ingestion is bound to worker ID, current registration generation,
step attempt, fence, workflow and step. An operation identity is checked
against PostgreSQL; only a SHA-256 reference is returned. Exact event retries
are idempotent; conflicting event IDs or attempt sequences are rejected.

Worker task trace context uses workflow and attempt identity. Span and trace IDs
are correlation values, never credentials. Attributes are bounded and
allowlisted; prompts, completions, retrieved text, tool arguments/results,
tokens and connection strings are not captured by default. Buffered diagnostic
spans use database receipt time; `occurred_at` is null unless verified by the
wire contract. Stable sequence/source/attempt tie-breakers define timeline
order when timestamps coincide.

Completeness statuses are `complete`, `partial`, and `unavailable`; responses
also expose machine-readable reason codes and known limitations:

- `complete`: every known attempt has an attempt-root summary; all stored
  batches report capture complete; no dropped count is present.
- `partial`: some diagnostic evidence exists but the above conditions do not
  hold.
- `unavailable`: no diagnostic spans are currently available, including after
  retention.

Reason codes distinguish no attempts, no spans, attempt/root coverage
mismatches, worker-reported incomplete capture, unknown capture completeness,
and reported dropped events. Known limitations explicitly state that exporter
health is not persisted, a lease expiry does not prove process death, unmanaged
operations are not observed by contract, distributed recordings are not
linked, and diagnostic timestamps represent database receipt time.

`complete` means only that the instrumented worker capture reported no drops.
It does not prove complete LangGraph internals, arbitrary user code coverage,
or capture of direct/unmanaged network calls. Diagnostic traces are not M2
recordings and do not enable distributed strict replay.

## Retention and worker controls

Diagnostic retention defaults to 30 days, scans every 300 seconds, removes at
most 500 rows per batch, and caps each pass at 10 batches. Cleanup uses an
indexed diagnostic timestamp and does not remove workflow events, attempts,
or effect evidence. The operator may configure the retention window and bounded
scan parameters with the `AGENTRIX_DIAGNOSTIC_RETENTION_*` settings. Database
backups and storage-level retention remain operator responsibilities.

Worker inspection requires the existing worker credential and returns
generation, capability metadata, lease information, reported lifecycle status,
and active unexpired attempts. A missed heartbeat means the registration is
expired/unavailable, not proof that a process is dead. No drain/resume endpoint
is exposed: safely pausing claims needs a durable, version-checked desired
state and claim transaction integration. The implementation does not pretend
that marking a worker stopped safely relinquishes leased work.

OTLP is opt-in through `AGENTRIX_OTEL_EXPORTER=otlp` plus
`AGENTRIX_OTEL_ENDPOINT`. Rust/Python implementations bound exporter queue,
batch size, and timeout with `AGENTRIX_OTEL_MAX_QUEUE_SIZE`,
`AGENTRIX_OTEL_MAX_BATCH_SIZE`, and `AGENTRIX_OTEL_EXPORT_TIMEOUT_SECS`.
Endpoints reject credentials, query strings and fragments. Use HTTPS for a
non-loopback collector; exporter configuration does not provide transport
security. Export is disabled by default.

## Metric and explanation semantics

Per-workflow metrics report durable status, attempt and scheduled-retry counts,
lease-loss count, and means derived from persisted attempt timestamps. The
`handler_started_at - started_at` interval describes attempt startup; it does
not measure time waiting in the workflow queue. Execution duration uses
`completed_at - handler_started_at`. Managed operation counts, failures, and
mean durations derive from retained diagnostic spans and can decrease after
retention. Queue-wait duration, result-submission latency, and diagnostic
ingestion latency remain unavailable because the schema has no unambiguous
timestamps for those boundaries. Workflow completion/failure rates over a
window and global operational rates are not implemented. Explanations select
only reason codes backed by persisted attempt/event/diagnostic evidence;
otherwise the API returns `insufficient_evidence`.

## Verification matrix

| Requirement | Status | Evidence / limitation |
|---|---|---|
| Diagnostic schema, PostgreSQL ingestion and retention | PASS locally | Locked Rust workspace suite and explicit PostgreSQL retention integration passed; combined retention verified current and authoritative/effect evidence remained. |
| Rust/Python OpenTelemetry setup | PASS locally (scoped) | Rust `otel` builds/resource-bound tests, Python exporter tests, a three-mode benchmark, an OTLP receiver run, and unreachable-collector process runs passed. A full OpenTelemetry Collector deployment remains unverified. |
| LangGraph node spans | PASS locally | Combined distributed RAG acceptance persisted node spans with attempt/worker attribution. |
| LangChain callback spans | PASS locally | Combined distributed mixed-language acceptance persisted callback spans with attempt/worker attribution. No external provider was called. |
| Trace IDs and attempt correlation | PASS locally (scoped) | Combined PostgreSQL process acceptance, duplicate diagnostic delivery and concurrent worker ownership checks passed. External collector cross-language correlation remains unverified. |
| Timeline, trace, metrics, explain API/CLI | PASS locally (scoped) | Rust route tests, Python client/CLI tests, and process E2E passed. Queue wait, result submission, diagnostic ingestion and global-window metrics remain unavailable. |
| Worker inspection | PASS locally | Authenticated DB route and SDK tests include active attempt count and avoid secret-bearing metadata. |
| Worker drain/resume | DEFERRED | No safe persistent claim-pause model currently exists; no mutation endpoint was added. |
| OTLP export and failure isolation | PASS locally (scoped) | OTLP benchmark receiver accepted 619 spans in 39 gRPC batches with zero receiver failures or sensitive hits. Combined and standalone unreachable-collector runs completed durable work. No full collector pipeline was run. |
| Full mixed-worker process matrix | PASS locally | Combined test passed with a live coordinator, Rust worker, two Python processes and isolated PostgreSQL; all required mixed workflow, RAG, concurrency, crash/recovery, restart, duplicate, cancellation, failure, security and retention assertions passed. |
| Performance baseline | PASS locally (descriptive) | Disabled/local/OTLP benchmark completed with 30 samples and 3 warmups per workload/mode; p50/p95 and database growth are recorded above. Worker CPU/RSS and SDK queue/drop counters were unavailable. |
| Dependency audit | RELEASE SECURITY BLOCKED | `uv audit --locked` exit 1: `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815` (8 records due duplicate entries); no fix versions. Not accepted or ignored here. |
| Hosted CI | NOT VERIFIED | No hosted GitHub Actions run was inspected. |

## Prior local verification record (historical)

The following evidence was recorded in an earlier local run with disposable
Docker PostgreSQL. It predates M4.5.2 and does not include the new combined suite
or performance benchmark.

Environment: Windows 11, Python 3.12, uv 0.13.5, Cargo/Rust 1.99.0,
disposable Docker PostgreSQL 16.15 at `127.0.0.1:55433`. The task-created
container and database were isolated from the local PostgreSQL service.

| Command | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS |
| `cargo test --locked --workspace` with isolated database | PASS: 144 passed, 2 ignored, 0 failed. |
| `cargo build --locked --workspace` | PASS |
| `cargo check --locked -p agentrix-coordinator --features otel` | PASS |
| `cargo check --locked -p agentrix-worker --features otel` | PASS |
| `cargo test --locked -p agentrix-coordinator --features otel` | PASS: 113 passed, 2 ignored, 0 failed; includes OTLP configuration and PostgreSQL integration tests. |
| `cargo test --locked -p agentrix-worker --features otel` | PASS: 8 passed, 0 failed; includes OTLP endpoint validation. |
| Explicit Rust process acceptance, `worker_process_acceptance -- --ignored --test-threads=1` | PASS: 2 independent-process tests. |
| `uv sync --locked --all-packages --all-extras` | PASS: 124 resolved, 121 packages checked. |
| `uv run ruff check .` | PASS |
| `uv run ruff format --check .` | PASS: 161 files formatted. |
| `uv run mypy packages/python-sdk/src` | PASS: 94 source files. |
| `uv run pytest` with isolated PostgreSQL and pgvector acceptance enabled | PASS: 384 passed, 0 skipped; includes actual coordinator/worker processes and PostgreSQL-backed diagnostics. |
| PostgreSQL-backed `tests/test_durable_e2e.py -ra` | PASS: 9 passed; includes coordinator/worker processes, LangGraph node spans, LangChain callback span persistence, and worker/attempt attribution. |
| OTLP outage workflow checks | PASS (scoped): a PostgreSQL-backed coordinator workflow and independent Python-worker workflow each completed with local collector port 55434 unavailable. |
| OTLP successful export smoke | PASS (scoped): one real coordinator workflow completed; local OTLP HTTP receiver accepted one 2,708-byte protobuf export request. This receiver validates transport/protocol delivery, not a full Collector pipeline. |
| Fresh core wheel build/install, `uv pip check`, import isolation, installed CLI help | PASS: core imports without OTEL, LangGraph, LangChain Core, or httpx. |
| Fresh wheel `[otel]` extra install and `uv pip check` | PASS: telemetry package and OpenTelemetry imports work in a clean Python 3.12 venv. |
| `git diff --check` | PASS. |
| Successful OTLP collector export and performance benchmark | NOT RUN. |
| `uv audit --locked` | EXIT 1: 8 records, 4 distinct Chroma advisories; no fixed versions. Release security remains blocked. |

## Remaining limitations and separate gates

M4.5 is technically accepted locally. This does not clear the four Chroma
advisories: release-security approval remains blocked and no risk acceptance
was granted. Hosted CI remains unverified, and production readiness has not
been assessed. A full OpenTelemetry Collector pipeline and exporter-side queue,
drop, and failure counters are unverified or unavailable. Queue-wait,
result-submission, diagnostic-ingestion, and global workflow-rate metrics
remain unavailable because their required boundaries are not persisted or
exposed. Worker drain/resume remains deferred until durable claim pausing can
be implemented without bypassing fencing. M4.6 remains not started.
