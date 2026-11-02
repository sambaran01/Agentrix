# Testing strategy

## Test pyramid
**Unit (M1):** schema validity, invalid YAML, path resolution, fault matching, effect counting, report serialization.
**Integration (M1):** callable agent through simulator to assertions and atomic JSON report; clean-install smoke test.
**Recording (M2.1):** opt-in managed-tool capture, canonical JSON, faults/errors,
effect IDs from the ledger, completeness, redaction/unavailable markers, bounded
atomic storage, and safe schema-v1 reads. **Replay (M2.2):** exact ordered calls
through a replay-only boundary; no handler/live fallback; completeness and
availability preflight; argument/type/order divergence; outcome reconstruction;
historical effects never recommitted; CLI exit behavior and plugin trust boundary.
**Recovery (M3):** crash at every state/effect boundary, stale leases, duplicate delivery, coordinator restart.
**Security (M4):** unauthorized tool blocked, approval persisted/expired/rejected, input injection and redaction.
**End-to-end (M5):** UI backed by actual run records, safe local bind, trace-to-assertion navigation.
**Performance (M6):** reproducible concurrency, fault rate, latency, sampled process resources, and provider-audited effect safety. Local M6 acceptance passed on 2026-10-26: three matched 1,000-workflow profiles, a combined crash/restart/outage profile, live Redis lifecycle tests, PostgreSQL fault tests, and a separate provider idempotency cohort. Publisher queue saturation and slow-worker isolation have explicit tests. Raw evidence and limitations are in `docs/M6_DISTRIBUTED_ACCEPTANCE.md`; the load harness still requires disposable pgvector, and live Redis tests require a real Redis service. Queue depth and exact dropped-hint counts are not exposed. Resource sampling is periodic and the fault profile had collection errors. The M6 CI smoke job is configured but hosted execution is unverified.

## Mandatory M1 cases
1. Invalid schema version and unknown keys rejected.
2. Duplicate YAML keys and unsafe tags rejected.
3. Fresh initial state for each run.
4. Timeout before execution produces zero commits.
5. Timeout after commit records one commit and returns timeout.
6. Unsafe retry produces two commits and fails max-effect assertion.
7. Idempotent retry produces one commit and passes.
8. Missing state path fails.
9. CLI nonzero exit for failing scenario.
10. Atomic JSON report with version and event evidence.
11. Offline CLI unsafe refund exits `1` with two actual committed effects and a failed maximum-effect assertion.
12. Offline CLI safe refund exits `0` with one actual committed effect and passing assertions.
13. Report retrieval validates schema version, bounds file size, and rejects unsafe run IDs without executing code.

## Mandatory M2.1 cases
1. Recording is disabled by default and does not create recording artifacts.
2. Sync/async calls, read-only responses, tool errors, all configured faults, and
   idempotent/non-idempotent retries are captured at the managed boundary.
3. Captured effect IDs match actual ledger records, including commit-before-timeout;
   responses and retries do not invent effects.
4. Concurrent call sequence follows invocation boundary order; unfinished calls
   make completeness `INCOMPLETE`, independent of assertion/run status.
5. Canonical JSON preserves strict types and rejects unsupported/non-finite data.
6. Sensitive payloads are explicitly unavailable; reader re-redacts untrusted
   files; artifact bounds, UUID paths, symlink checks, and atomic writes are tested.
7. Recording persistence failures remain separate from scenario outcomes and are
   visible to SDK/CLI callers.

## Mandatory M2.2 cases
1. Exact sync/async replay returns captured responses and never invokes a
   registered handler.
2. Missing, extra, reordered, wrong-tool, wrong-argument, JSON-type, and
   canonicalization mismatches fail closed with value-free diagnostics.
3. Incomplete recordings and unavailable/redacted agent input, request,
   idempotency key, and response payloads are rejected before invocation.
4. Recorded before/after timeout, service error, handler error, and idempotent
   replay outcomes preserve caller-visible error/response classes.
5. Historical effect IDs remain distinct from new commits; replay creates no
   effect ledger or reconstructed final state and does not reevaluate assertions.
6. Concurrent calls follow the capture sequence; cancellation propagates without
   leaving replay-managed tasks.
7. Invalid IDs, corrupt/unsupported artifacts, and CLI success/divergence/error
   exit codes are exercised with temporary artifact roots.

## Mandatory M2.3 cases
1. Exact ordered interactions and agent output match; changed nested output,
   scalar JSON type, missing key/null, and array contents produce value-free
   path diagnostics.
2. Extra, missing, reordered, changed-tool, and changed-argument interactions
   reuse strict replay and are reported as divergence, never reordered.
3. Missing, redacted, malformed, or unsupported capture/source-report evidence
   is unavailable/error rather than a successful comparison.
4. Historical assertion outcomes and final state are never reused as current
   evidence; requiring those categories yields `UNAVAILABLE`.
5. Required-category policy, optional unavailable categories, mixed results,
   status precedence, replay agent errors, and CLI exit/JSON behavior are tested.
6. Comparison size, depth, node, and difference bounds prevent unbounded diffs;
   diagnostics and machine output omit compared values.

## Mandatory M2.4 cases
1. Core SDK import and ordinary CLI work without LangGraph installed; requesting
   the adapter gives a clear optional-dependency diagnostic.
2. Compiled async graphs support explicit input/output mapping, multiple nodes,
   conditional routing, run-local initial state/config, exceptions, and
   cancellation; checkpointed graphs are rejected.
3. `ToolNode` wrappers use injected per-invocation context and preserve tool
   schemas, validation, invocation limits, faults, effects, and concurrency
   isolation; no global context or simulator is introduced.
4. Safe and unsafe refund graphs produce one and two committed effects
   respectively; assertions classify them PASSED and FAILED.
5. Recording uses the existing capture; strict replay calls no original handler
   and preserves redaction/mismatch failures; regression reuses that replay and
   detects output or interaction drift.
6. Graph-internal state and direct external calls are explicitly outside
   recording/replay guarantees. Optional CLI plugin discovery uses existing
   trusted entry points.

## Mandatory M2.5 cases
1. Deterministic fake provider and fixture retriever produce the grounded RAG
   answer offline; absent, empty, stale, or conflicting evidence yields the
   explicit insufficient-evidence output.
2. Provider timeout/error/rate-limit/malformed output and retrieval
   timeout/backend/malformed responses are typed, recorded, and do not invent
   model output or source documents. Empty/partial/stale injected results remain
   distinguishable observations.
3. Model/retrieval limits, cancellation, concurrent run isolation, and v2 capture
   sequence are verified at the managed boundaries.
4. Strict replay checks v2 requests/outcomes with zero provider/retriever calls;
   changed requests diverge and unavailable redacted requests/responses fail
   closed. Regression reuses replay and detects output drift.
5. Citation assertions reject document IDs not observed in retrieval, while
   documentation limits the claim to reference membership rather than semantic
   grounding.

## Mandatory M2.6 hardening cases
1. Installed core and all-extras wheels resolve from locked project metadata;
   `pip check`, package entry points, and optional-dependency absence are tested.
2. Installed CLI exercises safe/unsafe refunds, report JSON, offline RAG,
   LangGraph integration, recording, strict replay, and regression exit codes.
3. Refund assertions inspect exact committed effects and commit-before-timeout
   ordering; replay produces no new effects and redacted keys fail closed.
4. Caller cancellation persists the requested managed-boundary recording before
   propagating cancellation; symlinked report roots are rejected on read/write.
5. Locked dependency audit, local Markdown link checking, and `git diff --check`
   are recorded; hosted CI status is reported separately from local results.

## CI gates (M1–M2.6)
Install the locked core workspace first and verify core import/CLI without
optional provider modules; then install the locked optional LangGraph and OpenAI
extras and run Ruff, format check, mypy, pytest, CLI help/scenario validation,
both offline refund demos, RAG scenarios, managed model/retrieval record/replay,
LangGraph safe/unsafe/plugin/replay/regression tests, and offline adapter tests.
Build the SDK wheel, install it in fresh core-only and all-extras environments,
run `pip check`, inspect entry points, and exercise the installed console script.
Audit locked dependencies. Use exact repo configuration. No claims of green
checks before running; hosted workflow completion is a separate result.

## M3.1–M3.4 Rust gates
The independent Rust CI job uses stable Rust and runs:

- `cargo fmt --all -- --check`
- `cargo clippy --workspace --all-targets -- -D warnings`
- `cargo test --locked --workspace`
- `cargo build --locked --workspace`

The Python CI job remains independent and does not install Cargo. M3.1 tests
cover canonical typed-ID parsing/serialization, safe configuration defaults and
invalid values, stable JSON health/version/error contracts, concurrent router
requests, and bounded graceful shutdown with an active request. M3.2 PostgreSQL
tests run against a disposable PostgreSQL service and use unique per-test
schemas; they require AGENTRIX_TEST_DATABASE_URL naming an agentrix_test
database and fail rather than silently skip when it is absent. They cover
migration apply/verify, transactional creation and rollback, status transitions,
terminal immutability, optimistic conflicts, concurrent transitions, event
ordering, JSON persistence, repository/process restart, API pagination, and
readiness degradation. M3.3 execution tests additionally verify sequential
claim/commit, event and attempt history, concurrent claim exclusion, lease
renewal/expiry, fencing-token monotonicity, stale commit rejection, handler
failure/panic/timeout, multiple workflows, cancellation, and an execution-enabled
coordinator process resuming expired work without rerunning a completed step.
Run that dedicated suite with
`cargo test --locked -p agentrix-coordinator --test execution_integration -- --test-threads=1`.
It uses the same isolated `agentrix_test` database and never silently skips.
M3.4 retry tests run against real PostgreSQL in
`cargo test --locked -p agentrix-coordinator --test retry_integration -- --test-threads=1`.
They verify transient retries and backoff, exhaustion without an extra claim,
retry eligibility and concurrent claims, cancellation during retry wait, stable
operation keys, non-repeatable ambiguous outcomes, versioned manual resolution,
confirmed-applied recovery, query-only reconciliation, timeout-after-commit,
pre-invocation lease expiry, event evidence, and sanitized evidence. All tests
use disposable `agentrix_test[_suffix]` schemas. M3.5+ will cover Python worker
protocol compatibility; M6 tests additionally cover duplicate Redis Streams
delivery against PostgreSQL truth, bounded hint/poll behavior, a 1,000-workflow
fault/restart experiment, and comparable baselines.

M3.5 adds mocked HTTPX contract tests for strict response models, unknown enum
rejection, additive fields, UUID/datetime parsing, pagination, timeout and
ambiguous POST behavior, sanitized errors, bounded responses, and API methods.
`tests/test_durable_e2e.py` launches the Rust binary built with the
non-production `test-support` feature against a disposable loopback PostgreSQL
database. It submits a three-step workflow from Python, checks outputs/events/
attempts, restarts the coordinator, verifies persisted state, rejects an
unknown handler, observes an ambiguous external operation and version conflict,
resolves only with explicit evidence, and cancels a delayed step before its
successor is claimed. CI sets `AGENTRIX_DURABLE_TEST_DATABASE_URL`; without it
pytest reports the test as skipped rather than representing it as verified.

## M3.6 reliability audit
The local M3.6 audit adds actual child-process termination tests (not merely
raised exceptions) for coordinator death during handler execution and after
confirmed external-operation evidence is committed but before handler result
persistence. They assert lease reclaim/fencing and no repeated operation when
confirmed-applied evidence exists. The full Rust/PostgreSQL suite also covers
transaction rollback, stale claims, retry/reconciliation, cancellation,
shutdown, and restart. The audit separately labels crash points without a
dedicated forced-termination test; see `docs/M3_RELEASE_READINESS.md`.

`scripts/m3_performance_baseline.py` measures local real-PostgreSQL workflow
creation, first claim, handler-result commit, event retrieval, and a three-step
workflow. It reports sample p50/p95 without thresholds and is an observation,
not a production performance guarantee.

## Test design rules
Use deterministic reference agents and simulators, fixed seeds, bounded waits, and isolated temporary directories. Do not require paid LLM APIs or network for core CI. Separate measured benchmarks from synthetic expected outputs.

## Acceptance reporting
Each task completion states test names, commands, observed results, unrun checks, environment, and remaining risks. Failing tests are not “known acceptable” without explicit approval.

## M4.1 worker control-plane checks
Unit and PostgreSQL integration tests cover protocol/version validation,
capability bounds, credential parsing and digest comparison, registration
replacement/idempotency, concurrent initial registration, monotonic heartbeat
sequences, duplicate request replay, stale generations, database-time expiry,
heartbeat/expiry serialization, lifecycle event ordering, bounded metadata,
and preservation of existing workflow rows. Worker route tests require
authentication and verify sanitized error responses.

The real process acceptance test is intentionally ignored by ordinary `cargo
test` because it starts the Rust coordinator and two worker OS processes
against an isolated database. It uses OS process termination (not merely a
returned error) to kill one worker and restart the coordinator, then verifies
lease expiry, generation replacement, stale-generation rejection, and worker
reconnection. Run it explicitly after building workspace binaries:

```powershell
$env:AGENTRIX_TEST_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
cargo build --locked --workspace
cargo test --locked -p agentrix-coordinator --test worker_process_acceptance -- --ignored --test-threads=1
```

CI runs ignored process acceptance tests in its PostgreSQL service job.

## M4.2 remote execution checks

Remote repository integration tests use a fresh PostgreSQL schema and cover
REMOTE/LOCAL claim isolation, server-side capability filtering, per-worker
concurrency, generation/fence validation, result receipt idempotency, and
conflicting duplicate results. The ignored `independent_workers_execute_a_sequential_workflow`
acceptance test starts one coordinator and two independent worker OS processes
against PostgreSQL. It verifies sequential step completion, that separate
workers handle concurrent workflows, OS-process kill and lease-based recovery
with a new fence/attempt, coordinator restart while workers remain alive, and
cancellation preventing stale completion. It requires the `test-support`
feature for the coordinator's pure `test.delay` fixture.

```powershell
$env:AGENTRIX_TEST_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
cargo build --locked --workspace
cargo test --locked -p agentrix-coordinator --features test-support --test worker_process_acceptance -- --ignored --test-threads=1
```

`tests/test_durable_e2e.py::test_python_client_submits_to_independent_remote_workers`
starts a real coordinator and two worker processes, then uses the installed
Python durable client to submit and inspect a three-step remote workflow. It is
skipped unless `AGENTRIX_DURABLE_TEST_DATABASE_URL` explicitly names a loopback
disposable database containing `test` or `e2e`. CI runs it against its
disposable PostgreSQL service. It supplements the Rust process acceptance; it
does not mock the HTTP service or PostgreSQL path.

These checks demonstrate local crash/recovery behavior for pure handlers, not
exactly-once invocation, external-effect recovery, secure remote deployment, or
production-scale throughput. Hosted CI still requires an actual completed run.

## M4.3 Python worker checks

Python unit tests cover strict protocol parsing, handler registration and
safety, bounded synchronous execution, async execution, cancellation, result
retry, configuration, and optional LangGraph/LangChain adapters. The
`tests/test_durable_e2e.py` acceptance cases run independent Python worker
processes against the Rust coordinator and a disposable PostgreSQL database;
they cover echo and framework handlers, lease recovery after an OS process
kill, coordinator restart, and cancellation preventing stale completion.
These cases are skipped unless `AGENTRIX_DURABLE_TEST_DATABASE_URL` names a
loopback disposable database.

```powershell
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
uv run pytest -q tests/test_durable_e2e.py -ra
```

Set the LangGraph/LangChain extras for framework cases. A local in-memory
simulation tool call verifies managed-boundary wiring only; it is not persisted
as a remote external effect. These tests do not establish Python sandboxing,
exactly-once invocation, distributed M2 replay, arbitrary network isolation, or
hosted CI success.
## M4.4 RAG reliability checks
Offline tests cover seeded local policy fixtures, deterministic embeddings,
retrieval fault transforms, duplicate-aware ranking metrics, literal answer
checks, versioned comparison reports, recording v3 and strict managed-boundary
replay. Chroma and Qdrant tests use local/in-memory clients. pgvector tests
require an explicitly configured isolated database with the vector extension
and must fail rather than substitute mocks when that service is expected.

The distributed RAG acceptance test starts the independent Python worker
against the Rust coordinator and PostgreSQL, then verifies a persisted
LangGraph output across healthy, empty, irrelevant, stale, contradictory,
timeout, and unsupported-citation retrieval cases. The Python durable E2E file
also exercises independent worker crash/recovery, coordinator restart,
cancellation, and mixed Rust/Python execution. Run it with:

    $env:AGENTRIX_DURABLE_TEST_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
    uv run pytest -q tests/test_durable_e2e.py -ra

It is skipped without the explicit disposable DSN; unit tests do not substitute
for that acceptance path. The pgvector adapter test uses
`AGENTRIX_PGVECTOR_TEST_DSN` and requires a real disposable database with the
`vector` extension; it creates and removes only its uniquely named test table.
The Chroma/Qdrant and pgvector local adapter checks can be run with:

    uv run pytest -q tests/test_vectordb_integrations.py -ra

The 2026-10-24 local run used an ephemeral pgvector PostgreSQL container and
passed this real integration test. See [M4 RAG acceptance](M4_RAG_ACCEPTANCE.md)
for exact versions, commands, process evidence, and test counts. Hosted workflow
results must be checked separately.

The locked dependency audit reports unpatched advisories for the optional
Chroma dependency. CI excludes only those four advisory IDs with
`--ignore-until-fixed`; this exception remains until upstream publishes fixes.
This exception does not make the audit clean or approve the release risk. The
2026-10-24 audit returned exit code 1 for `chromadb==1.5.9`; release remains
blocked until patched versions are available or a human explicitly accepts a
scoped risk. Re-run the audit against the lockfile before release and remove
the exception when the advisories are resolved.

## M4.5 observability evidence

Focused tests validate trace context, node/callback span ancestry, bounded
diagnostic DTOs, authenticated attempt-bound ingestion, exact retry
idempotency/conflict rejection, timeline ordering and provenance, per-workflow
metrics, retention, and Python SDK/CLI parsing. PostgreSQL integration tests
use a disposable database. The acceptance record distinguishes unit and DB
evidence from independent-process coverage. The required full mixed-worker
matrix, real OTLP outage process run, and performance measurements remain
blockers; they are not treated as implicit passes. Exact commands and current
results are recorded in `docs/M4_OBSERVABILITY_ACCEPTANCE.md`.

`tests/test_durable_e2e.py::test_m45_combined_multi_worker_acceptance` runs one
coordinator with a Rust worker and two independent Python worker processes. It
waits for all worker registrations before submitting workflows, then exercises
mixed Rust/Python/LangGraph/LangChain execution, deterministic RAG and evaluation
spans, simultaneous Python ownership, crash/reclaim/fencing, coordinator restart,
lost result acknowledgment, cancellation, OTLP outage, sensitive-data checks,
and real diagnostic retention. The separate
`test_m45_otlp_failure_isolation` focuses on a Python worker with an unreachable
collector while it renews leases and submits a durable result. Both require
`AGENTRIX_DURABLE_TEST_DATABASE_URL` and fail when explicitly requested without
it.

`benchmarks/observability/run_baseline.py` runs the same fixed fixtures and
worker counts in diagnostics-disabled, local-persistence, and local-OTLP modes.
Warmups are excluded from the sample statistics. The harness reports measured
latencies, diagnostic-table storage growth, local receiver counts, and worker
CPU/RSS when available; it labels queue depth, dropped-span counts, and missing
timestamps as unavailable. Run all final local checks with
`pwsh -ExecutionPolicy Bypass -File scripts/run_m45_local_acceptance.ps1` after
configuring an isolated loopback `agentrix_test[_suffix]` database. It creates
and removes temporary schemas; it does not start or alter the host database
service. A run without that DSN cannot count as multi-process or benchmark
acceptance evidence.

## M4.6 distributed reliability evidence

`scripts/run_m46_distributed_stress.ps1` creates and removes an isolated
loopback pgvector container and temporary credential, then reuses the existing
Rust and Python test infrastructure. The default worker topology is two Rust
and two Python processes. It supports baseline (10), moderate (50), stress
(100), and sustained (at least 600 seconds) concurrency profiles. Each profile
uses fixed fixtures, three warmups per workload, and writes raw JSON under
ignored `target/distributed/`. The runner can also execute the full local
acceptance checks, combined process matrix, PostgreSQL interruption test, and
explicit ignored Rust worker-process tests. Usage and measured evidence are
in `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`.

The M4.6.1 follow-up added eight ignored real-process fault tests and six
PostgreSQL resilience tests. The fault matrix covers registration ACK loss,
claim response loss, lease renewal interruption, result commit/ACK loss,
diagnostic upload loss, worker death during renewal, coordinator restart, and
coordinator database-session interruption. PostgreSQL cases cover bounded pool
acquisition, statement timeout, row-lock waiting, deadlock rollback, transaction
rollback/retry, and replacement-pool recovery. The full Rust workspace run and
the explicitly invoked process tests passed against the runner's isolated
PostgreSQL 18.6/pgvector 0.8.7 container.

Run the combined full acceptance entry point on Windows with Docker available:

    pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunFullAcceptance -RunM461DatabaseAcceptance

This starts one loopback-only disposable database, sets the repository's
`AGENTRIX_TEST_DATABASE_URL`, `AGENTRIX_DURABLE_TEST_DATABASE_URL`, and
`AGENTRIX_PGVECTOR_TEST_DSN` variables, serializes database tests, and removes
the container and generated credential on exit. `cargo test --workspace`
alone requires the same isolated `AGENTRIX_TEST_DATABASE_URL`; an unset URL is
a setup failure, not a passed or meaningful product test result.

The dedicated repeat command accepts `-LivenessRuns N` with
`-RunCombinedAcceptance` and writes sanitized run logs under
`target/distributed/m46-liveness/`. After the Python heartbeat fixes, the final
repetition campaign passed 30 standard runs, 10 runs with coordinator and
workers at below-normal OS priority, and 10 runs with 50 ms injected delay on
proxied Python task requests. Earlier failed runs remain in the artifacts: the
below-normal exploratory batch had three failures in ten runs, and the first
delayed batch failed on run 6 after five passes. The deterministic tests now
cover the heartbeat sequence gap after a lost request and ensure fatal heartbeat
loss cannot return as a clean process exit.

Run the three final-code campaigns with:

    pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunCombinedAcceptance -LivenessRuns 30
    pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunCombinedAcceptance -LivenessRuns 10 -LivenessBelowNormalPriority
    pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/run_m46_distributed_stress.ps1 -SkipStress -RunCombinedAcceptance -LivenessRuns 10 -LivenessProxyDelayMilliseconds 50

M4.6 is technically accepted locally. Release security remains blocked by the
locked Chroma advisories; hosted CI and production readiness are separate gates.

Controlled performance entry points are `-RunScalingProfile` and
`-RunCapacityProfile`. They compare same-size fixture runs and vary client
concurrency, Python process count, or per-worker task concurrency. The runner
still fixes diagnostics on, worker polling, and SQL pool configuration; it
requires two workers of each language. Documented measurements are descriptive
and do not claim a platform-wide throughput limit. See
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md` for raw artifact paths and
unavailable metrics. M4.6 is technically accepted locally; release security,
hosted CI, and production readiness remain separate gates.

## M5.1 control-plane acceptance

The local dashboard checks use the existing coordinator API and a disposable
PostgreSQL/pgvector container. From Windows PowerShell, run the complete
database-gated Rust/Python acceptance and console API tests with:

```powershell
.\scripts\run_m46_distributed_stress.ps1 `
  -RunFullAcceptance -RunM51ConsoleApiTests -SkipStress
```

The runner uses PostgreSQL 18.6 with pgvector 0.8.7, applies migrations to its
own database, and deletes its task-owned container and temporary credential in
`finally`. In the 2026-10-25 run, Rust formatting, Clippy, workspace tests,
release build, explicit Rust worker-process acceptance, PostgreSQL integration
and resilience tests, and console API tests passed. The Rust workspace had
158 passing tests and 10 explicitly ignored fault/process tests; the two
required Rust worker-process tests were then run explicitly and passed 2/2.
The Python suite passed 420/420 with the disposable database configured; the
four focused durable E2E cases and the full 12-test durable E2E group passed.

Frontend gates from `web/` are:

```powershell
npm run typecheck
npm run lint
npm test -- --run
npm run build
```

The 2026-10-25 frontend run passed typecheck, lint, 45 tests across 14 files,
and production build. The JavaScript bundle was 374.21 kB (109.91 kB gzip).
The separate real-browser entry point is:

```powershell
uv run python web/e2e/launch_browser_acceptance.py `
  --manual-restart-controls --wait-minutes 10
```

It starts one coordinator, one Rust worker, two Python workers, Vite, and
disposable PostgreSQL; seeds completed, failed, mixed-language, RAG, and live
workflows; and serves the browser only on loopback. During the manual window,
`disconnect` and `reconnect` exercise a coordinator process outage without
restarting workers, database, or frontend. The reconnect check requires all
three worker heartbeats to advance without registration-generation regression
and a new Python workflow to persist and complete. The 2026-10-25 real-browser
run visibly checked ready → unavailable → ready and inspected the completed
post-restart workflow, mixed LangGraph/LangChain trace, worker registry, RAG
fault/evaluation evidence, and evidence-based failure explanation. The
launcher preserves sanitized logs under ignored `target/` and removes its
container and credentials on normal exit or failure.

The local dependency command `uv audit --locked` exited 1 on 2026-10-25 with
eight vulnerability records representing four unique Chroma advisory IDs and
no fix versions. That is a release-security blocker, not a clean audit. Hosted
CI was not verified; local tests do not satisfy that gate. See
`docs/M5_CONTROL_PLANE_ACCEPTANCE.md` for per-requirement evidence and known
unavailable fields.

## M5.2 developer studio acceptance

M5.2 follows the checked-in roadmap: workflow DAG authoring, local M2 replay
comparison inspection, and persisted per-workflow metric evidence. The
simulation Testing Workbench is a separate scope. The M5.2 entry point and
current results are in `docs/M5_STUDIO_ACCEPTANCE.md`.

Graph validation tests cover duplicate/missing/self dependencies, duplicate
edges, cycles, explicit roots, and the legacy all-omitted chain. PostgreSQL
tests cover the legacy-chain migration, same-workflow foreign keys, and
dependency-gated claims. HTTP tests cover invalid payloads before persistence,
bounded handler and graph projections, and executable handler allowlisting.
Local and remote execution tests check stable ordinal selection among ready
nodes, one active attempt per workflow, retry blocking, fencing, and fail-fast
cancellation. The Python durable-client tests check that an unset dependency
field is omitted on the wire, whereas `depends_on=[]` selects graph mode.

Run the database-backed Rust suite against an isolated migrated PostgreSQL
database with pgvector; set `AGENTRIX_TEST_DATABASE_URL` to that disposable
database's DSN. Keep the Python durable E2E and pgvector suites on the same
isolated infrastructure only when tests are scheduled serially, using the
repository's `AGENTRIX_DURABLE_TEST_DATABASE_URL` and
`AGENTRIX_PGVECTOR_TEST_DSN` variables. Do not point any of them at a host or
production database. Before the Python durable E2E process test, explicitly
build the coordinator with test handlers:

```powershell
cargo build --locked -p agentrix-coordinator --features test-support
```

The E2E runner starts a coordinator executable; a passing test depends on the
binary containing the registered `test.*` handlers. Do not infer binary
provenance from a prior workspace build. The full gates are:

```powershell
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked --workspace --release
uv sync --locked --all-packages --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
uv run pytest
uv audit --locked
npm --prefix web run typecheck
npm --prefix web run lint
npm --prefix web test -- --run --pool=forks --maxWorkers=1
npm --prefix web run build
git diff --check
```

The real-browser entry point remains:

```powershell
uv run python web/e2e/launch_browser_acceptance.py `
  --manual-restart-controls --wait-minutes 10
```

It starts disposable
PostgreSQL/pgvector, a coordinator, independent Rust and Python workers, and
the Vite console on loopback. Browser acceptance must create an explicit DAG,
observe persisted dependencies and step states after reload, inspect timeline
and trace attribution, import real `agentrix regress --save-artifact` outputs
for `MATCH`, `REGRESSION`, and `UNAVAILABLE`, and exercise coordinator
disconnect/reconnect. Browser-import tests must reject malformed, oversized,
unsupported-version, and unexpected raw-value fields. Import itself neither
executes replay nor uploads the artifact.

Metric integration tests create controlled persisted attempts and diagnostic
spans and verify exact per-workflow aggregates. They assert `null` for queue
wait and result-submission latency; zero or a guessed duration is incorrect.
The UI must not display a cost estimate without persisted token usage and a
versioned price source. The Chroma advisories remain a separate release
security blocker even when the functional tests pass.


## M7 policy and durable-approval acceptance

M7 requires unit/API tests for strict versioned policy parsing, exact-match/default precedence, malformed policy rejection, canonical fingerprints, protected workflow authentication, actor-field rejection, missing/invalid credential handling, safe errors, response cache controls, bounded pages, duplicate decisions, conflicting decisions, and route contracts. Python tests must prove no-policy wire compatibility, versioned policy validation, and separation of operator and worker credentials. Frontend tests must prove memory-only credential handling, server-backed state after reconnect, stage distinctions, approval/rejection interaction, and no credential persistence or automatic decision retry.

## Studio LLM workflow labs

The LLM Engineering Studio tests use deterministic fake provider bindings and
hash embeddings by default; they never require paid inference. Cover RAG
corpus/retrieval/answer evidence, temporary index cleanup, registered case
selection, explicit provider opt-in, timeouts/cancellation, malformed provider
responses, raw-content redaction, artifact tamper checks, and browser disclosure
acknowledgement. Keep fixture evidence distinct from real provider evidence.
For prompt-injection tests, assert only the supported canary/reflection/tool-call
indicators and preserve the wording that no indicator does not prove resistance.
Live provider-backed smoke tests require a separately authorized run and must be
reported separately from these deterministic suites.

The PostgreSQL integration suite must verify request/decision/event atomicity; concurrent approve/reject produces one winner; expiry and changed-input superseding; pending cancellation; `WAITING_APPROVAL` allocates no attempt; an authorized handler-start receipt is immutable; a stale lease/fence cannot start; coordinator and worker restart do not bypass the gate; and protected external-operation records require an authorized start. Run against disposable loopback PostgreSQL/pgvector. Do not use or modify the host PostgreSQL service.

Real-process acceptance must use the actual coordinator, independent worker processes, real persisted approvals, a provider invocation counter, and browser data read from PostgreSQL. Cover pending/no approval, valid approve, reject, expiry, missing and invalid credentials, duplicate and concurrent decisions, coordinator/worker restart, changed payload, stale generation/fence, pending cancellation, unprotected compatibility, protected effect idempotency/reconciliation, and browser disconnect/reconnect. Record approval transitions and provider invocation counts. A passing component mock or compile check is not real-process evidence. M6 1,000-workflow profiles are not repeated unless an execution-critical path or measured requirement makes them necessary; targeted dispatch/recovery regressions are mandatory.
## Real-metrics dashboard acceptance

Dashboard tests must prove formulas at fixed timestamps and window boundaries,
including terminal outcomes, valid start/terminal durations, minimum percentile
sample counts, attempt retry denominators, worker registration/lease/capacity,
pending approvals, and dependency-aware database-ready backlog. Include
successful empty database results separately from coordinator/PostgreSQL/API
failures. Historical worker utilization must remain unavailable without stored
samples. Exercise status/time/sort/pagination filters, deep links, persisted
DAG/attempt/trace correlation, and absence of raw payloads. The root URL and
/?demo=true must make equivalent real-data requests; no production fallback
may use dashboard fixtures. Browser acceptance must cover empty and populated
real PostgreSQL data, coordinator disconnect/reconnect, Redis outage with
polling fallback, and navigation from failed-run KPIs to the corresponding
persisted filter. See docs/REAL_METRICS_ACCEPTANCE.md for the contract and
recorded evidence.
