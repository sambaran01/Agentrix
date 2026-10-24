# M4 Observability Acceptance (M4.5)

**Status: acceptance incomplete; M4.6 not started.** This report records local
implementation and verification without claiming production readiness. M4.4
release security remains blocked by the four unresolved Chroma advisories in
`docs/M4_RAG_ACCEPTANCE.md` and ADR-031. No risk acceptance is granted here.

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
| Mixed worker acceptance | Rust process tests and Python process E2E | Rust + Python coordinator execution and Python LangGraph are independently exercised. The full requirement of two Python workers plus Rust worker, crash/restart, OTLP outage, RAG and drain matrix has not been run as one acceptance suite. |
| Performance baseline | None | Required disabled/local/OTLP comparison and p50/p95 measurements remain outstanding. |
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
lease-loss count, and means derived from persisted attempt timestamps. Claim
latency uses `handler_started_at - started_at`; execution duration uses
`completed_at - handler_started_at`. Managed operation counts, failures, and
mean durations derive from retained diagnostic spans and can decrease after
retention. Queue-wait and result-submission latencies remain null because the
current schema has no trustworthy timestamps for those boundaries. Workflow
completion/failure rates over a window and global operational rates are not
implemented. Explanations select only reason codes backed by persisted
attempt/event/diagnostic evidence; otherwise the API returns
`insufficient_evidence`.

## Verification matrix

| Requirement | Status | Evidence / limitation |
|---|---|---|
| Diagnostic schema, PostgreSQL ingestion and retention | PASS (scoped) | Full Rust DB suite, including attempt-bound ingestion, dedup/conflict and retention preserving authoritative event rows. |
| Rust/Python OpenTelemetry setup | PASS (build/config, wire smoke, and outage scoped) | Rust `otel` feature tests, Python exporter tests, PostgreSQL-backed coordinator/Python-worker processes with an unreachable local collector, and a successful Rust OTLP HTTP export to a local protocol receiver. A full OpenTelemetry Collector pipeline remains unverified. |
| LangGraph node spans | PASS (scoped) | Local callback and real Python-worker RAG acceptance assert node span presence and persisted parent linkage. |
| LangChain callback spans | PASS (scoped) | Callback unit tests assert callback identity, parent relationships, failure/duration semantics, payload absence and managed-boundary dedup; independent Python-worker/PostgreSQL acceptance verifies persisted runnable spans retain attempt and worker attribution. No live external provider. |
| Trace IDs and attempt correlation | PASS (scoped) | Protocol/diagnostic tests and database-backed worker E2E. Cross-language span export correlation to an external collector is unverified. |
| Timeline, trace, metrics, explain API/CLI | PASS (scoped) | Rust route tests, Python model/client/CLI tests, and process E2E. Global-window metrics remain out of scope. |
| Worker inspection | PASS (scoped) | Authenticated DB route and Python SDK tests include active attempt count and avoid secret-bearing metadata. |
| Worker drain/resume | DEFERRED | No safe persistent claim-pause model currently exists; no mutation endpoint was added. |
| OTLP export and failure isolation | PASS (scoped) | A PostgreSQL-backed coordinator workflow emitted one 2,708-byte OTLP HTTP protobuf request accepted by a local protocol receiver. Separate coordinator and independent Python-worker workflows completed with an unreachable local collector. No full collector pipeline or combined mixed-worker matrix was run. |
| Full mixed-worker process matrix | PARTIAL | Real coordinator/PostgreSQL, Rust worker, Python worker, and durable client are exercised; two simultaneous Python workers and full crash/restart/RAG/OTLP matrix not run together. |
| Performance baseline | NOT VERIFIED | No reproducible run comparing disabled, local, and OTLP modes; no p50/p95, queue, database growth, or CPU/memory figures. |
| Dependency audit | RELEASE SECURITY BLOCKED | `uv audit --locked` exit 1: `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815` (8 records due duplicate entries); no fix versions. Not accepted or ignored here. |
| Hosted CI | NOT VERIFIED | No hosted GitHub Actions run was inspected. |

## Local verification record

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

## Remaining acceptance blockers

M4.5 remains incomplete because successful export to a functioning collector
and a reproducible disabled/local/OTLP performance baseline are not verified,
required multi-process combinations are not all covered together (notably two
independent Python workers and the full failure matrix), and four Chroma
advisories remain unresolved in the fresh audit. Safe worker drain is
deliberately deferred until a durable claim-pause state can be implemented and
tested without bypassing fencing. Hosted CI remains unverified. M4.4's Chroma
security blocker remains separate and unresolved. M4.6 remains not started.
