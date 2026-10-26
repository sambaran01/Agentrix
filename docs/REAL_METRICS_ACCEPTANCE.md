# Real Metrics and Dashboard Acceptance

**Status:** Implemented locally; technical acceptance is pending real
database/process evidence. This document records the data contract and the
verification actually completed. No widget may substitute a plausible-looking
value for missing data.

## Metric-to-data-source matrix

All time-windowed values use the coordinator's PostgreSQL clock and one
inclusive-start/exclusive-end interval `[as_of - window, as_of)`. Windows are
bounded to 30 days. A successful query with no matching observations returns a
measured zero for counts and `null` plus `sample_count: 0` for rates and
percentiles. A failed/unavailable source is represented as unavailable with a
safe error state; it is never converted to zero. Every response exposes its
source, calculation, unit, sample count, and availability/provenance.

| Metric or widget | Authoritative source | Calculation and inclusion rules | Unit and window | Sample and availability contract | Refresh/error behavior |
|---|---|---|---|---|---|
| Total runs | `workflow_runs.created_at` | Count persisted workflows created in the selected interval, regardless of current state. | workflows; selected window | Count is the sample count; measured zero for an empty interval. | Shared Overview query, at most every 60 seconds while visible; source failure shows unavailable. |
| Failed runs | `workflow_runs.status`, `completed_at` | Count terminal `FAILED` runs whose terminal timestamp is in the interval. `NEEDS_ATTENTION` is not treated as terminal failure. | workflows; terminal time in selected window | Count is sample count; zero is measured. | Same metrics request and refresh behavior. |
| Success rate | Terminal `workflow_runs` | `COMPLETED / (COMPLETED + FAILED + CANCELLED)` by terminal timestamp. Cancelled runs remain in the denominator and are not successes. Nonterminal and missing-terminal rows are excluded. | percent; selected terminal window | `sample_count` is the terminal denominator. Rate is null when denominator is zero. | Same metrics request; unavailable on source failure. |
| P50 / P95 / P99 latency | First persisted `workflow.started` event and `workflow_runs.completed_at` | Duration is terminal timestamp minus the earliest start event for the run. Exclude missing/invalid pairs. PostgreSQL `percentile_cont`; p50 requires at least 1 observation, p95 at least 20, and p99 at least 100. | milliseconds; terminal time in selected window | Each percentile has its own sample count and minimum; below minimum it is null, never estimated. | Same metrics request; bounded to selected interval. |
| Retry rate | `workflow_step_attempts.started_at`, `attempt_number`; persisted retry events | Started attempts in the interval with `attempt_number > 1` divided by all started attempts in the interval. First attempts are denominator only. Scheduled retry events remain separate evidence and do not count as an execution until an attempt exists. | percent; attempt-start window | `sample_count` is all started attempts; null for zero attempts. | Same metrics request; unavailable on source failure. |
| Active workers / capacity | `worker_registrations` lifecycle, heartbeat lease, capabilities; live `workflow_steps` leases | Healthy workers are `ACTIVE` with an unexpired PostgreSQL lease. Registered workers are reported separately. Capacity is the sum of `max_concurrency` for healthy registrations; active slots are current unexpired `RUNNING` step leases. | workers and slots; point-in-time at `as_of` | Snapshot counts and capacity are measured; unknown capability does not become zero capacity. | Shared health/metrics query; at most every 60 seconds while visible. |
| Pending approvals | `workflow_approvals` | Count `PENDING` requests with `expires_at > as_of`. This is a current gauge, not a historical count. | approvals; point-in-time | Count is measured if the M7 table is available; otherwise unavailable (never a fabricated zero). | Shared health/metrics query; source failure is explicit. |
| DB-ready backlog | `workflow_runs`, `workflow_steps`, dependencies, leases, approval state | Count steps eligible by durable database state: run is `PENDING`/`RUNNING`; step is `PENDING`, due `RETRY_WAIT`, or has an expired reclaimable lease; all dependencies are `COMPLETED`; no other live step lease exists in that workflow. Exclude cancelled/terminal workflows, `WAITING_APPROVAL`, future retries, and live-claimed work. This is not a count of currently dispatchable work: runtime, handler compatibility, and worker capacity are not joined. | DB-ready steps; point-in-time at `as_of` | Zero is measured only when the query can determine all candidate policy bindings. If an already-approved protected candidate needs Rust fingerprint revalidation that SQL cannot safely reproduce, the gauge is unavailable instead of counting a possibly stale approval. | Shared metrics query; bounded indexed query and explicit unavailable metadata. UI labels this distinction. |
| Execution activity | `workflow_runs.status`, `completed_at` | Count completed, failed, and cancelled runs by terminal transition time in fixed-duration buckets anchored at `window_start`. No creation-time proxy. | workflows per bucket; selected window | Each series is measured; the bucket contains its terminal-observation sample count. Empty buckets are zero only after a successful query. | Shared historical-series request; no more frequent than 60 seconds while visible. |
| Latency distribution chart | Start events and terminal `completed_at` | Per-bucket P50/P95/P99 using the same duration rules and sample minima as latency KPIs. | milliseconds; terminal-time buckets | Each point includes count; insufficient samples produce null percentiles. | Same historical-series request. |
| Failure categories | Terminal failed runs, terminal attempts, exact structured `error_code`, retry decision, allowlisted diagnostic `error_category` | Count failed workflows once each. Use only exact allowlisted structured categories/codes and `EXHAUSTED` retry evidence. All unsupported/missing evidence is `Unknown / unclassified`; do not substring-match exception messages. Diagnostics are best-effort, so the response states partial provenance when used. | failed workflows; terminal window | Counts are measured from persisted evidence; no category is inferred from free-form text. | Bounded aggregate query; unavailable if authoritative run data cannot be read. |
| Worker utilization history | No historical capacity samples currently exist | Historical active slots, capacity, and utilization remain unavailable until actual bounded samples are durably recorded. A current snapshot must not be projected backward into a time series. | percent and slots; selected window | `availability=unavailable`, with reason `historical_samples_not_recorded`; current active/capacity snapshot remains independently available. | No synthetic fallback or polling-generated browser history. |
| Recent executions | `workflow_runs`, attempts, terminal timestamps | Server-side paginated/filterable persisted runs; stable sort by selected timestamp then ID. `time_basis=created_at` filters creation windows; `time_basis=completed_at` filters terminal windows so a failed-run KPI deep link shows the same cohort. Duration only when valid start/terminal evidence exists. | one run per row; selected window | Empty page is an empty state only after a successful API response. | Bounded pagination and status/window filters; row opens its persisted run ID. |
| Needs Attention | Failed/attention runs, due/expired leases, pending approvals, unknown external operations, exhausted retries, worker leases/lifecycle events | Each item is created from persisted evidence with a documented threshold and evidence link. No age-only “stuck” classification. Unsupported classes are omitted, not fabricated. | evidence-backed items; current snapshot or selected interval as specified per item | Counts reflect returned evidence, not hardcoded totals. | `GET /v1/console/attention`, bounded to 20 items and 30 days; source errors remain visible. |
| System health | Coordinator health, PostgreSQL query/extension probe, Redis publisher runtime, worker registration leases | Components report `healthy`, `degraded`, `unavailable`, or `unknown`. Redis outage with PostgreSQL polling fallback is degraded, not execution-unavailable. Versions are displayed only when obtained from a live source. | component state; point-in-time | Unconfigured optional Redis and unavailable probes are distinct states. | Health polling is separate from expensive aggregates and bounded to 30 seconds while visible. |
| Workflow graph and step inspector | Persisted workflow graph, steps, attempts, events, diagnostic spans, policy and approval evidence | Render exact persisted nodes/edges and selected-step evidence. Trace spans are separate from DAG edges. Redact outputs and secrets according to existing APIs; unavailable evidence is labeled. | one persisted run | Each panel reflects the queried run/step; no synthetic nodes, durations, attempts, logs, or errors. | Existing bounded detail endpoints and TanStack Query caching. |

## Existing and implemented API contract

Reusable existing routes include `GET /health/live`, `GET /health/ready`,
`GET /version`, `GET /v1/workflows` (bounded cursor/status/time filters),
`GET /v1/workflows/{id}/graph`, `/steps`, per-step `/attempts`, `/timeline`,
`/trace`, `/events`, `/metrics`, and the M7 approval routes. The existing
`GET /v1/console/overview` is not a terminal-activity contract: its status
snapshot filters by creation time, while recent failure selection uses
`updated_at`. It must not be used as a substitute for terminal counts or
latency observations.

| Route | Bound and source contract |
|---|---|
| `GET /v1/console/metrics?window_seconds=86400&bucket_seconds=3600` | Window is 1 second–30 days, bucket is positive and bounded to at most 256 points. Returns one repeatable-read PostgreSQL snapshot (`as_of`) containing totals, terminal outcomes, rates/percentiles and their sample counts, current worker/approval/queue gauges, failure categories, and actual bucket series. Each metric has source/unit/state/availability/sample metadata. |
| `GET /v1/console/health` | Bounded health probes for coordinator, PostgreSQL, pgvector, optional Redis and both worker runtimes. Redis polling fallback is explicit; no raw configuration or version strings are included. |
| `GET /v1/console/workflows?window_seconds=86400&as_of=...&status=FAILED&sort=completed_at_desc&time_basis=completed_at&limit=25&offset=0` | Max 30-day window, page size 1–100 and offset 0–100,000. Status, sort, and `time_basis=created_at|completed_at` are allowlisted (default: `created_at`). Rows include persisted start/duration when available, latest attempt worker attribution, attempt/retry counts, and a real workflow ID. |
| `GET /v1/console/attention?window_seconds=86400&limit=10` | Max 30-day detection window and at most 20 evidence-backed items. Each item has an evidence identifier/type and a stable link target. No age-only stuck count is synthesized. |

The older `GET /v1/console/overview` is retained for compatibility and is not
used for operational terminal metrics. It reports present statuses for
creation-window workflows and selects old failure rows by `updated_at`; it
cannot serve as the new terminal-time contract. Workflow graph, step, attempt,
event, trace, and policy routes remain the authoritative selected-run evidence.

The failed-run KPI links with the metrics response's exact `as_of` and
`window_seconds` and requests `time_basis=completed_at`; this prevents the
workflow explorer's normal creation-time filter from omitting a run created
earlier but failed inside the selected interval.

Migration `0011_real_metrics_query_indexes.sql` adds access paths for terminal
timestamps, workflow start events, attempt start times, pending work, expired
leases, and active worker assignments. Query-plan and representative-data
measurements are pending real disposable PostgreSQL access; indexes are not a
performance claim. Query SQL and exact source calculations are in
`crates/agentrix-coordinator/src/persistence/repository.rs`.

## Data provenance and no-demo rule

The Overview is allowed to display measured or transparently derived values
from persisted coordinator data. Simulated providers, simulation faults, local
recordings/replay, and test fixtures remain supported capabilities, but they do
not feed operational dashboard metrics unless a real persisted execution
created the corresponding evidence. Production code must not select synthetic
metrics using query parameters, build flags, hardcoded run IDs, or fallback
objects. `/` and `/?demo=true` must request the same real data. Successful
empty results, unavailable services, and partial evidence are distinct states.

## Acceptance evidence — 2026-10-26

### Implementation and browser evidence

- Production Overview code no longer contains `VITE_DEMO_DATA`,
  `DEMO_DATA_ENABLED`, demo run records, synthetic graph nodes, or mock-data
  fallbacks. Repository search finds `/?demo=true` only in this acceptance
  contract, README/testing documentation, and the equivalence regression test.
- Browser smoke checks loaded both `/` and `/?demo=true` in the local console;
  the query parameter does not select demo data. With the coordinator
  unavailable, KPIs and charts showed unavailable states and stated that no
  dashboard values were being substituted.
- A real local stack was subsequently started on 2026-10-26. The browser showed
  two persisted pure-handler verification workflows, measured 100% success
  across those two terminal runs, 2/2 active workers, zero failed runs, zero
  retries, zero pending approvals, and zero DB-ready backlog. P95 was correctly
  unavailable with only two duration observations. The graph and step inspector
  showed the persisted Python echo step, its completed attempt, timestamps, and
  worker ID. PostgreSQL, pgvector, Redis, coordinator, and both worker runtimes
  reported healthy. Browser console review returned no warnings or errors.
- The Needs Attention feed currently includes two persisted worker-lease expiry
  events from the local verification restarts; the replacement Rust and Python
  workers are healthy. These are recovery evidence, not fabricated alerts.
- The workflow debugger renders persisted graph dependencies and selected-step
  attempts/events/spans. Timeline, trace, and attempt requests are separately
  bounded/cached; a failure in one evidence source does not hide another.
  Trace-capture status/reasons/limitations remain distinct from pagination
  completeness. Raw input/output and unmanaged logs remain unavailable.
- KPI and chart values use the common selected window. Percentile tooltips show
  duration sample counts and per-percentile availability; the P95 card preserves
  its sample count and server reason. System-health summary follows the
  coordinator's overall state while retaining optional Redis's own status.

### Local checks

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | Passed. |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | Passed. |
| `cargo test --locked --workspace` | Not complete: 38 Rust unit tests passed, then 9 approval integration tests failed their setup preflight because `AGENTRIX_TEST_DATABASE_URL` was unset. Cargo stopped before later integration targets, including the new metrics database tests. These are infrastructure-preflight failures, not passing tests. |
| `cargo test --locked -p agentrix-coordinator --test console_metrics` | Passed against a separately named isolated test database: 3 passed, 0 failed, 0 ignored. The non-empty fixture first reproduced a PostgreSQL `NUMERIC`/Rust `f64` decode error; rate expressions were explicitly cast to `DOUBLE PRECISION`, then all three tests passed. The isolated test database was removed afterward. |
| `cargo build --locked -p agentrix-coordinator -p agentrix-worker` | Passed for the local debug coordinator and worker binaries. |
| `cargo build --locked --workspace --release` | Blocked by Windows file access: the normal target could not replace `target/release/agentrix-coordinator.exe` (OS error 5). A serial build in an isolated target then failed inside `aws-lc-sys`/MSVC with `LNK1114` while overwriting its generated archive (access denied); NASM was also unavailable. No privileged software was installed. |
| `uv --cache-dir target/uv-cache sync --locked --all-packages --all-extras` | Passed; 122 packages checked. |
| `uv run ruff check .` | Passed: all checks passed. |
| `uv run ruff format --check .` | Passed: 207 files already formatted. |
| `uv run mypy packages/python-sdk/src` | Passed: 96 source files, no issues. |
| `uv run pytest` | Collected 485 items but did not complete. CLI end-to-end/regression tests emitted errors; the run then stalled at 3%. A focused reproduction and a minimal `socket.socketpair()` command both block in Windows loopback `accept()` while Python creates an asyncio event loop. The run was interrupted; pytest produced no final pass/fail/skip summary. No Python source files were changed. |
| Frontend typecheck | Passed (`npm run typecheck`). |
| Frontend lint | Passed (`npm run lint`). |
| Frontend tests | Passed: 23 files, 172 passed, 0 failed (`npm run test -- --run --maxWorkers=2`). |
| Frontend production build | Passed. Vite reports a 864.82 kB minified JavaScript chunk (249.26 kB gzip), above the 500 kB warning threshold; route-level chunk optimization has not been measured. |
| `git diff --check` | Passed. |

### Real-process, database, and performance evidence

- Reused the existing persistent Agentrix preview database container, not the
  host PostgreSQL service or a replacement database. It reported PostgreSQL
  18.6 with pgvector 0.8.7; the existing Redis container reported Redis 7.4.11.
  The application database had zero workflow runs before this verification.
  Migration versions 1–11 were present after startup; version 11 adds indexes.
- Started the real loopback coordinator at `127.0.0.1:8080`, Vite at
  `127.0.0.1:5173`, one authenticated Rust worker, one authenticated Python
  worker, and the existing Redis service. Coordinator health, `/health/ready`,
  the Vite metrics proxy, and the console metrics endpoint all returned
  successfully. PostgreSQL, pgvector, Redis, and both worker runtimes reported
  healthy.
- Created two real persisted, side-effect-free verification runs through
  `POST /v1/workflows`: `Local Rust worker check` using `json.identity` and
  `Local Python worker check` using trusted `python.agent.echo`. Both completed.
  The browser displayed their real run IDs, worker attribution, persisted graph,
  completed attempt, timestamps, and duration. No external provider effect was
  invoked. These runs are real database records, not dashboard fixtures.
- The live 24-hour metrics API returned HTTP 200 and reported two total runs,
  100% terminal success, two duration observations, 0% retries, 2/2 healthy
  workers, zero pending approvals, and zero DB-ready backlog. The P95 card
  remained unavailable because the documented minimum is 20 observations.
  Current health and populated-data browser acceptance are now evidenced for
  this local stack. A separate earlier stop/restart during testing produced two
  authentic lease-expiry attention records; current worker leases are healthy.
- The coordinator was configured for the optional Redis wake-hint path. Redis
  outage and PostgreSQL-polling fallback behavior were not fault-injected in
  this run. Provider invocation counts, restart recovery under active leases,
  and the full distributed stress scenarios were not rerun.
- Query plans and representative-dataset latency/throughput were not measured.
  The added indexes and database statement timeout are implementation details,
  not a performance claim. Historical worker utilization remains unavailable
  until historical capacity samples exist. Queue depth is explicitly a
  database-ready backlog and does not claim current worker compatibility or
  dispatch capacity.

### Security and separate gates

- Independent review found that credential-shaped diagnostic labels such as
  `sk_live_...` could pass the earlier sanitizer. Python diagnostic batching and
  OTLP recording now reject known key prefixes and long opaque tokens; Rust
  persistence applies matching targeted redaction. Python, Rust, and API
  regression coverage was added. This is targeted prefix detection, not general
  secret or PII detection. The console remains loopback-bound; raw input/output
  and unmanaged logs are not exposed in the Overview.
- `uv audit --locked` could not reach `https://api.osv.dev/v1/querybatch` because
  DNS resolution failed. Previously identified Chroma advisories remain
  unresolved; no risk acceptance or advisory suppression was made.
- Hosted CI was not run or verified.
- Production readiness was not assessed.
- **Technical acceptance is not granted** until database-gated tests, real
  coordinator/worker scenarios, populated-data browser acceptance, query-plan
  measurements, and the blocked build/test checks have reproducible evidence.
  Release security, hosted CI, and production readiness remain separate gates.
