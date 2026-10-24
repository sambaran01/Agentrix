# M4.6 Plan: Distributed Reliability, Security, and Release Evidence

## Scope
Use and extend the current PostgreSQL-backed worker acceptance infrastructure. Prefer test and evidence changes. Change production code only after a reproducible test exposes a correctness or security defect, and keep any fix narrow. Do not implement a new telemetry/metrics subsystem, a cosmetic drain flag, M4.7/M5, or commit/push/publish.

## Repository audit

### Existing protections
- `persistence/pool.rs` bounds pool connections and acquire/statement timeouts.
- `persistence/repository.rs` claims with transactional row locking/`SKIP LOCKED`; attempts, owners, registration generations, and fencing tokens are persisted.
- Worker routes use the configured shared bearer credential; request JSON is validated and the router caps bodies at 2 MiB.
- Diagnostic inserts are idempotent and attempt/fence-correlated; ingestion cannot mutate authoritative workflow state.
- Python handlers are explicitly registered, `python.*` names only, and must declare `PURE`. Registry selection does not import or execute workflow-supplied Python. A registered handler is still trusted OS-process code, not a sandbox.
- External-effect evidence distinguishes attempted/committed/unknown outcomes; execution is at least once, not exactly once.
- Existing tests include real PostgreSQL integration, Rust worker-process acceptance, durable Python E2E, mixed workers, restart/recovery, RAG diagnostics, retention, and OTLP failure coverage.

### Gaps/risks
- There is no distributed load harness or M4.6 sustained-load evidence.
- Existing process tests do not prove the requested registration/claim/handler/renewal/result/diagnostic/coordinator/DB interruption matrix.
- Fairness, retry/diagnostic pressure, resource use, and PostgreSQL reconnection are not measured at load.
- Queue wait, result submission latency, and global rate lack an unambiguous persisted derivation; keep them unavailable.
- Workflow routes are unauthenticated and depend on loopback isolation. Do not expose them through a broad proxy.
- `chromadb==1.5.9` remains affected by the four requested PyPA advisories; `uv audit --locked` exits 1 with eight package/advisory records and no fix versions. Core and `qdrant` wheel installs omit Chroma, but the `chroma`/`rag` extras intentionally include the vulnerable integration; preserve the release blocker.
- Hosted status lookup for current HEAD returned 404; hosted CI is unverified.

## Pre-change evidence
- Docker is available with local `pgvector/pg18-trixie`; disposable PostgreSQL 18.6 with pgvector 0.8.7 worked on a dynamic loopback port. The host Windows PostgreSQL 18 service was left unchanged, and the container/temporary credential were cleaned up.
- `cargo test --locked --workspace` passed with a configured disposable PostgreSQL URL.
- Explicit Rust ignored process acceptance: 2 passed.
- Python durable E2E: 11 passed.
- Full Python suite: 394 passed, 1 skipped only because `AGENTRIX_PGVECTOR_TEST_DSN` was omitted; the isolated pgvector test then passed separately. Re-run the full suite with all three discovered DSNs before final evidence.
- `cargo fmt`, Clippy, Ruff, Ruff format, mypy, optimized Rust build, core wheel install, and `qdrant`-only install passed.

## Ordered tasks

### Task 1 — Reproducible disposable acceptance runner
**Description:** Extend the existing `scripts/run_m45_local_acceptance.ps1` pattern into one M4.6 runner that creates a disposable pgvector container when requested, assigns a loopback ephemeral port, creates a temporary random credential outside the repository, sets the repository-discovered Rust/Python/pgvector DSNs, invokes the existing acceptance commands, and cleans up its own container and credential in `finally`. Do not restart or connect to host PostgreSQL.

**Acceptance criteria:**
- [ ] Refuses non-loopback, host PostgreSQL, or non-test database targets.
- [ ] Requires Docker and a pgvector image explicitly; never substitutes mocks.
- [ ] Applies bounded startup and per-command timeouts and shows sanitized logs.
- [ ] Removes only the container/files created by this run on success and failure.
- [ ] Full Python run has no avoidable pgvector skip.

**Verification:** Run the script through setup, Rust database suite, both Rust process tests, Python durable E2E, full Python suite, and a forced startup-failure cleanup path.

**Dependencies:** None.

**Files likely touched:** `scripts/run_m46_local_acceptance.ps1`, `docs/TESTING_STRATEGY.md`.

**Estimated scope:** Medium.

### Task 2 — Authentication/authorization endpoint matrix
**Description:** Document every route from `app.rs` and add missing negative tests using existing router/PostgreSQL test patterns. Keep the loopback unauthenticated workflow API boundary explicit; worker endpoints retain their existing bearer auth and ownership/fence checks.

**Acceptance criteria:**
- [ ] Matrix includes route, method, auth, authorization boundary, validation/body limit, sensitive fields, and error behavior.
- [ ] Tests cover missing/invalid/duplicate credentials, stale registration generation, wrong owner, forged fence, unknown protocol, malformed/oversized JSON, cross-workflow references, and replayed requests where applicable.
- [ ] Responses/logs do not echo credentials, inputs, or internal DB details.

**Verification:** `cargo test --locked -p agentrix-coordinator --test worker_auth --test worker_http --test remote_execution_integration -- --test-threads=1` plus focused Python protocol/HTTP tests.

**Dependencies:** Task 1 for disposable DB execution.

**Files likely touched:** `crates/agentrix-coordinator/tests/worker_http.rs`, `crates/agentrix-coordinator/tests/remote_execution_integration.rs`, `docs/SECURITY.md`.

**Estimated scope:** Medium.

### Task 3 — Durable invariant and external-effect evidence
**Description:** Audit the existing transaction/attempt/effect ledger behavior against the requested invariants and add only missing regression assertions. Keep actual handler invocations distinct from accepted commits; do not claim universal exactly-once execution.

**Acceptance criteria:**
- [ ] At-most-one accepted terminal result, single valid attempt owner, stale fences/generations rejected, terminal/cancel states remain terminal, retry budget enforced, completed steps do not rerun, duplicate acknowledgments do not duplicate authoritative events, diagnostics cannot mutate workflow state, reclaim preserves attempts.
- [ ] Timeout-before/after effect, lost ack, crash after effect, reused idempotency key, and unknown reconciliation outcome remain distinguishable and safely handled.
- [ ] No unsupported remote effectful handler is enabled.

**Verification:** PostgreSQL-backed `remote_execution_integration` and `retry_integration`; add process-level case only where existing process harness can prove it.

**Dependencies:** Task 1.

**Files likely touched:** `crates/agentrix-coordinator/tests/remote_execution_integration.rs`, `crates/agentrix-coordinator/tests/retry_integration.rs`, `docs/EXECUTION_MODEL.md`.

**Estimated scope:** Medium.

### Task 4 — Real-process crash and PostgreSQL interruption matrix
**Description:** Extend process tests for bounded failures at registration, claim, handler, lease renewal, result submission/acknowledgment, diagnostic upload, coordinator restart/shutdown, and disposable PostgreSQL stop/recovery. Reuse `tests/test_durable_e2e.py` and existing process helpers; inject only controlled failures and do not add mock-only acceptance.

**Acceptance criteria:**
- [ ] Each executed case records the fault point, bounded recovery time, attempts/fences, persisted workflow state, and diagnostic truth.
- [ ] Database reconnect and pool-acquire timeout behavior are observed against the disposable container.
- [ ] No stale result is accepted and no ambiguous external effect is silently replayed.
- [ ] Any unsupported fault point is explicitly marked unavailable/not tested, not passed.

**Verification:** Targeted process tests with configured loopback DB and bounded pytest timeout; inspect sanitized child logs.

**Dependencies:** Tasks 1 and 3.

**Files likely touched:** `tests/test_durable_e2e.py`, `crates/agentrix-coordinator/tests/worker_process_acceptance.rs`, `docs/TESTING_STRATEGY.md`.

**Estimated scope:** Large, split into registration/lease/result and coordinator/database slices before implementation.

### Task 5 — Distributed stress benchmark
**Description:** Add a deterministic real-process harness under `benchmarks/distributed/`, reusing the coordinator, Rust worker, Python workers, durable client, and PostgreSQL fixtures. Provide selectable baseline (10), moderate (50), stress (100), and configurable sustained profiles, but record achieved load rather than promising capacity.

**Acceptance criteria:**
- [ ] Workloads cover pure, mixed language, LangGraph, deterministic RAG, retry-heavy, and high-diagnostic execution without paid LLM calls.
- [ ] Report throughput and completed workflows/s, p50/p95/p99 end-to-end latency, attempts/retries/failures, PostgreSQL connections and DB growth, CPU/RSS where observable, and actual worker participation.
- [ ] Queue depth/claim latency are reported only if observable; queue wait, submit latency, and global workflow rate remain explicitly unavailable unless authoritative evidence is found.
- [ ] Fixed fixtures/seeds, sample counts, warmup, config, versions, machine metadata, and raw ignored outputs make runs reproducible.

**Verification:** `uv run python benchmarks/distributed/run_stress.py --workflows 10 --concurrency 10 --workers rust:1,python:2 --output target/distributed/m46-smoke.json`; also run 50/100 only when host resources allow and one sustained profile with a bounded duration.

**Dependencies:** Task 1; share no production-state changes.

**Files likely touched:** `benchmarks/distributed/run_stress.py`, `benchmarks/distributed/README.md`, `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`.

**Estimated scope:** Large, split harness and measurement/reporting into separate checkpoints.

### Task 6 — Telemetry and sensitive-data verification
**Description:** Verify the Rust/Python OTLP queue, batch, timeout, failure isolation, and shutdown bounds from source and existing exporter tests; run unavailable-collector process cases; extend synthetic-secret checks only for uncovered output surfaces.

**Acceptance criteria:**
- [ ] Queue, batch, and exporter timeouts are bounded and config bounds are tested.
- [ ] Workflow state and heartbeat/lease progress continue when export fails; shutdown remains within configured bounds.
- [ ] Queue depth/drop counts are explicitly unavailable if SDKs do not expose them.
- [ ] Synthetic credentials, prompts, retrieved documents, and tool arguments are absent from DB/API/CLI/OTLP outputs where those surfaces are exercised.

**Verification:** Existing Rust OTLP resource-bound tests, `test_m45_otlp_failure_isolation`, sensitive-data integration checks, and bounded shutdown assertions.

**Dependencies:** Task 1.

**Files likely touched:** Existing telemetry tests only if a gap is demonstrated, plus `docs/SECURITY.md` and acceptance report.

**Estimated scope:** Small to medium.

### Task 7 — Supply chain and release artifact checks
**Description:** Re-run locked audits; inspect current advisory records and wheel extras; verify clean core and non-Chroma optional installs, locked extras, wheel contents/metadata, release binaries, CLI, and durable-client smoke execution. Do not remove Chroma or weaken the audit without a verified fix and compatibility evidence.

**Acceptance criteria:**
- [ ] `uv audit --locked` exact exit/status and all Chroma advisory IDs are recorded.
- [ ] Core and `qdrant` wheel installs omit Chroma; `chroma`/`rag` remain identified as vulnerable configurations.
- [ ] Release-mode coordinator, Rust worker, Python worker, CLI, and durable client are exercised from clean artifact paths where the existing harness supports it.
- [ ] No credentials/local artifacts enter built artifacts.

**Verification:** Locked uv sync/audit, isolated wheel installs, `cargo build --locked --workspace --release`, process acceptance with release paths where configurable, and artifact inspection.

**Dependencies:** Tasks 1 and 4.

**Files likely touched:** `pyproject.toml` or test scripts only if packaging defect is proved; otherwise report/docs only.

**Estimated scope:** Medium.

### Task 8 — Acceptance report, security/testing/roadmap docs
**Description:** Record verified test environment, fault outcomes, exact counts, measured load, and remaining unavailable metrics. Update the release/security/testing gates and roadmap only after the relevant evidence exists.

**Acceptance criteria:**
- [ ] `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md` covers environment/topology, achieved loads, metrics, recovery matrix, invariants, security findings, package evidence, limitations, and commands.
- [ ] Security and test strategy describe route trust boundaries, trusted-handler limits, PG assumptions, at-least-once semantics, and reproducible acceptance entry points.
- [ ] Roadmap M4.6 status changes only if every technical gate passes; Chroma and hosted CI remain explicit; no production-readiness claim is made.

**Verification:** Cross-check every claim against command output/raw artifacts and run `git diff --check`.

**Dependencies:** Tasks 2–7.

**Files likely touched:** `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`, `docs/SECURITY.md`, `docs/TESTING_STRATEGY.md`, `ROADMAP.md`.

**Estimated scope:** Medium.

### Task 9 — Architecture and execution contract docs
**Description:** Align user-facing deployment and execution documentation with verified behavior without changing contracts or implying exactly-once semantics.

**Acceptance criteria:**
- [ ] README and architecture state supported PostgreSQL/deployment assumptions, loopback trust boundary, and measured capacity limits.
- [ ] Execution and replay docs distinguish invocation, attempt, effect, commit, response, and acknowledgment and state worker trust and replay limits accurately.
- [ ] No unverified claim is copied from previous milestone text.

**Verification:** Check links, cross-reference the acceptance report and source semantics, then run `git diff --check`.

**Dependencies:** Task 8.

**Files likely touched:** `README.md`, `ARCHITECTURE.md`, `docs/EXECUTION_MODEL.md`, `docs/REPLAY_DESIGN.md`.

**Estimated scope:** Medium.

### Task 10 — Decision and technology-stack records
**Description:** Record only M4.6 decisions/tradeoffs that are supported by verified findings, and keep the stack/dependency status current.

**Acceptance criteria:**
- [ ] Decision records do not overwrite prior ADR history; any new record captures rationale, alternatives, and consequences.
- [ ] Technology stack records current PostgreSQL/pgvector and optional Chroma security limits without broadening audit exceptions.

**Verification:** Cross-check against locked manifests, audit output, and current runtime configuration.

**Dependencies:** Tasks 7–9.

**Files likely touched:** `docs/DECISIONS.md`, `docs/TECH_STACK.md`.

**Estimated scope:** Small.

## Final verification checkpoint
- [ ] `cargo fmt --all -- --check`
- [ ] `cargo clippy --locked --workspace --all-targets -- -D warnings`
- [ ] `cargo test --locked --workspace`
- [ ] `cargo build --locked --workspace --release`
- [ ] `uv sync --locked --all-packages --all-extras`
- [ ] `uv run ruff check .`
- [ ] `uv run ruff format --check .`
- [ ] `uv run mypy packages/python-sdk/src`
- [ ] `uv run pytest`
- [ ] `uv audit --locked` (expected exit 1 while Chroma advisories remain)
- [ ] Explicit Rust worker process, Python durable E2E, combined stress, crash/recovery, DB interruption, security-negative, OTLP failure, retention, wheel-install tests
- [ ] `git diff --check`

## Gate policy
- **Technical acceptance:** only if stress, recovery, DB interruption, invariants, security tests, regression gates, and reproducible benchmark evidence pass at reported achieved load.
- **Release-security approval:** blocked while supported vulnerable Chroma configurations remain without a fix or explicit external risk decision; no risk acceptance is granted here.
- **Hosted CI:** unverified until actual successful hosted runs can be inspected.
- **Production readiness:** not implied; requires a separate operational/security decision.

## Risks
| Risk | Mitigation |
|---|---|
| Host PostgreSQL/credentials modified | Use task-created loopback Docker container, random temp credentials, verified cleanup paths; never contact or restart host service. |
| Flaky process synchronization | Poll persisted registration/attempt/state with deadlines, not fixed sleeps; require every worker to participate. |
| Unsupported metrics reported as measured | Report `unavailable` and the reason. |
| Local capacity below target profile | Record the achieved load and resource constraint without extrapolation. |
| Chroma remains vulnerable | Keep the release blocker; core isolation is not presented as a fix for the optional feature. |
