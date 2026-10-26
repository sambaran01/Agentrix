# M6 distributed workers and benchmarking acceptance

**Status: M6 technically accepted locally on 2026-10-26.** Earlier M6.1/M6.2
blocker sections below preserve historical attempts; the final M6.2 evidence at
the end of this document supersedes their infrastructure and acceptance status.
Release security remains blocked by Chroma advisories, hosted CI is unverified,
and production readiness is not assessed.

## Scope and architecture

M6 requires Redis Streams coordination with PostgreSQL truth, horizontal
worker claims, duplicate-delivery tests, backpressure, a load generator, a
1,000-workflow fault/restart experiment, baseline comparisons, and CI gates.
The exit report must include completion, throughput, recovery, p95/p99, peak
resources, and provider-audited duplicate committed effects for supported
idempotent tools, along with failures and limitations.

The coordinator publishes a generic payload-free wake hint after workflow
creation and remote result commits. Its bounded publisher queue coalesces hints
and publisher writes trim the stream to 1,024 entries. This cap does not constrain
other trusted local Redis writers. Rust workers use bounded `XREAD`
requests, reconnect delay, command timeouts, and a 50 ms minimum hint-trigger
interval. Redis URLs accept only loopback `redis://` hosts. Workers still make
authenticated HTTP claims; PostgreSQL owns assignments, generations, leases,
attempts, and fencing. Periodic polling recovers missed hints and Redis outage.
Python workers continue their existing HTTP polling.

The worker treats a nil response from `XREAD BLOCK` as healthy idle time. The
stress harness accepts an explicit `--redis-url`, preflights it with a bounded
`PING`, passes it to the coordinator and Rust workers, and records whether Redis
hints were enabled. A process run still needs a live Redis-specific test that
proves hint consumption; successful PostgreSQL polling alone does not establish
that the Redis path was used.
`XREAD COUNT 16` bounds entries per read but not the byte size of entries from
other local Redis writers. The Redis instance and its write access must remain
isolated and trusted.

The approved effect evidence uses a separate local Rust test-support handler
and loopback provider process. The provider maintains its own append-only audit
outside PostgreSQL. Its measured cohort is kept separate from the 1,000-workflow
remote Python-worker load. Remote Python handlers remain pure. Unsafe external
effects are not treated as safe retries or as a zero-duplicate result.

## Requirements-to-tests evidence

| Requirement | Evidence collected | Status |
|---|---|---|
| Redis hints cannot authorize work | Rust security test binary compiled; duplicate/forged hint process case remains unrun without Redis. Even when run, its current completion assertions can be satisfied by PostgreSQL polling and do not independently prove hint consumption. | Not executed |
| Redis outage preserves PostgreSQL execution | `unreachable_redis_does_not_authorize_or_block_postgres_claims` against disposable PostgreSQL: 1 passed | Passed locally |
| Horizontal independent workers | `worker_process_acceptance -- --ignored --test-threads=1`: Rust process tests 2 passed | Passed locally |
| Crash/recovery boundaries | `fault_injection_process -- --ignored --test-threads=1`: 8 passed | Passed locally |
| Provider-side idempotent effect audit | Separate Rust/provider restart smoke: 4/4 workflows completed, four provider commits, zero duplicate commits, all four persisted as confirmed at crash and recovered from PostgreSQL evidence, one attempt each | Passed as a small smoke only |
| Deterministic benchmark fixtures and resource sampler | `tests/test_distributed_stress.py`: 13 passed after adding Redis target validation; psutil 7.2.2 is locked in the development dependency group | Passed locally |
| 1,000-workflow load and fault/restart | Invoked; refused before starting because installed PostgreSQL has no pgvector extension | Blocked |
| Comparable baseline profiles and full performance distributions | No full load run; no p50/p95/p99 or throughput claim is made | Not measured |
| Peak resource report for the full M6 profile | Sampler is implemented; no full profile ran, so no M6 peak result exists | Not measured |
| M6 CI gates | Redis-backed ignored tests and bounded benchmark jobs are configured in `.github/workflows/ci.yml` | Hosted run unverified |

## Independent review findings

- Redis `XREAD BLOCK` nil responses are healthy idle responses. The worker now
  classifies them separately from errors; the regression test passes, but live
  Redis behavior was not available locally.
- The load harness now requires an explicit Redis URL for M6 mode, validates
  loopback scope, performs a bounded `PING`, passes the URL to coordinator and
  Rust workers, and records only a redacted mode/endpoint summary.
- The forged/duplicate hint process test cannot establish that a worker
  consumed a hint because PostgreSQL polling may complete the workflow. Add a
  positive hint-consumption assertion before using it as M6 Redis-path evidence.
- The separate effect smoke recovered already confirmed operations from
  PostgreSQL. It did not exercise duplicate invocation, lost provider
  acknowledgment, or idempotency replay. No provider duplicate claim beyond
  that run's observed zero duplicates is made.
- The worker creates a Redis connection for each blocking read and the
  coordinator creates one for each publish. Connection churn under load is
  unmeasured. `XREAD COUNT 16` also bounds entry count, not entry bytes from
  other local Redis writers; isolate and trust Redis write access.

## Reproducible local evidence

The disposable PostgreSQL cluster was PostgreSQL 18.6 on Windows 11, bound to
127.0.0.1:55432 with a dedicated `agentrix_test` database. It was initialized
with `max_connections=20`; no installed pgvector extension was present. The
host PostgreSQL service was not modified. No Docker daemon, Redis server, or
pgvector-enabled container was available.

The provider smoke machine reported an Intel64 Family 6 Model 154 CPU, 12
logical CPUs, and 8,301,043,712 bytes of system memory. It used Rust 1.99.0,
Python 3.12.10, and the Windows PostgreSQL 18.6 build. These describe the local
smoke environment, not a completed capacity benchmark.

The provider-backed restart smoke ran:

```powershell
uv run python benchmarks/distributed/run_effect_cohort.py `
  --workflows 4 --warmups 1 --concurrency 2 `
  --delay-after-commit-ms 5000 --restart-after-commits 1 `
  --output target/distributed/m6-effects-final-smoke.json
```

It used one separate provider process and one coordinator restart. Four
provider-confirmed operations remained in persisted running attempts at the
crash. After restart, PostgreSQL evidence completed all four. No additional
provider commit or idempotent replay was observed, and persisted attempt counts
remained one per workflow. Provider operation IDs matched persisted operation keys.
The measured phase lasted 15.44 seconds, including its deliberate restart; this
small correctness run is not used to claim workflow throughput or latency
percentiles.
The raw report and JSONL provider audit are in the ignored `target/` directory.
This is a correctness smoke, not a throughput sample.

The Redis outage test ran as:

```powershell
cargo test --locked -p agentrix-coordinator --features test-support `
  --test redis_hint_security `
  unreachable_redis_does_not_authorize_or_block_postgres_claims `
  -- --ignored --test-threads=1
```

The full Rust workspace was run serially against the disposable PostgreSQL
database with `cargo test --locked --workspace -- --test-threads=1`: 190 passed,
0 failed, 12 ignored. Ignored cases include two Redis hint tests, which require
a live Redis service. The default parallel workspace run initially failed 8
PostgreSQL integration cases because the disposable cluster's 20-connection
limit was exhausted; the same workspace passed serially. PostgreSQL logs
confirmed `FATAL: sorry, too many clients already`.

After the final idle-response fix, `cargo test --locked -p agentrix-worker`
reported 10 passed, and `cargo clippy --locked -p agentrix-worker --all-targets
-- -D warnings` passed. The Python durable E2E run reported 11 passed and 1
skipped. The complete Python suite last reported 444 passed, 1 failed, and 2
skipped before the final Redis URL validation test was added. Its failure was the real
pgvector integration test attempting `CREATE EXTENSION vector` against this
PostgreSQL installation, which does not contain that extension. The focused
M6 distributed benchmark tests passed 13/13 after the final harness change.

## Verification

- `cargo fmt --all -- --check`: passed.
- `cargo clippy --locked --workspace --all-targets -- -D warnings`: passed.
- `cargo test --locked --workspace -- --test-threads=1`: 190 passed, 12 ignored.
- `cargo test --locked -p agentrix-coordinator --features test-support --lib`: 25 passed.
- `cargo build --locked --workspace --release`: passed.
- `uv sync --locked --all-packages --all-extras`: passed.
- `uv run ruff check .`: passed.
- `uv run ruff format --check .`: 200 files already formatted.
- `uv run mypy packages/python-sdk/src`: passed, 96 source files.
- Focused distributed tests: 13 passed after the Redis target validation change.
- An additional exploratory `mypy` run over benchmark scripts reported 14 diagnostics across benchmark/OTLP modules, including missing `grpc`/`psutil` stubs and nullable database rows. This is outside the required SDK mypy target and remains unresolved.
- Full Python suite: 444 passed, 1 failed, 2 skipped; pgvector failure is described above.
- `uv audit --locked`: exit 1; 8 findings across four unique Chroma advisories (`PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, `PYSEC-2026-3815`), with no fix versions reported by the audit.
- `git diff --check`: passed.

The 1,000-workflow command was invoked with PostgreSQL and Redis URLs pointed
at the disposable local setup. The M6 command requires reachable Redis so the
polling-only fallback cannot be mistaken for a Redis run:

```powershell
uv run python benchmarks/distributed/run_stress.py `
  --workflows 1000 --warmups-per-workload 1 --concurrency 50 `
  --require-redis `
  --restart-coordinator-after 500 --crash-python-worker-after 250 `
  --output target/distributed/m6-1000.json
```

It stopped at harness preflight with
`configured disposable PostgreSQL must have pgvector enabled`. Therefore no
M6 end-to-end latency percentiles, throughput, database growth, Redis backlog,
or full-profile peak CPU/RSS measurements are reported.

## Separate acceptance gates

- **M6 local technical acceptance:** not accepted; the 1,000-workflow run,
  duplicate-hint process test, backpressure load evidence, and baseline
  comparisons are missing.
- **Release security:** blocked by unresolved Chroma advisories. No exception or
  risk acceptance was added.
- **Hosted CI:** unverified; workflow edits do not establish a successful run.
- **Production readiness:** not assessed.

## Remaining work

Run the Redis-backed duplicate/forged-hint tests and M6 CI smoke with disposable
pgvector and Redis services. Run and retain the 1,000-workflow fault/restart
experiment, repeated comparable baselines, and complete sampled resource and
provider audit reports. Publish measured latency and throughput only from those
runs. Keep the release-security, hosted-CI, and production-readiness verdicts
separate.

## M6.1 follow-up — 2026-10-26

M6 remains **not technically accepted locally**. This follow-up records the
infrastructure investigation, offline harness improvements, and verification
performed after the previous acceptance report. Offline tests and compilation
do not replace live Redis/PostgreSQL process evidence.

### Workstream results

| Workstream | Changes/findings | Verified evidence | Live evidence |
|---|---|---|---|
| Test infrastructure | Docker CLI 29.9.2 is installed, but its Linux engine named pipe is absent. Podman/other checked runtimes and Redis-compatible server binaries are absent; WSL reports `Wsl/E_ACCESSDENIED`. PostgreSQL 18.6 binaries exist without `vector.control`. | No listener found on 5432, 5433, 55432, 6379, or 6380. `AGENTRIX_TEST_DATABASE_URL`, `AGENTRIX_DURABLE_TEST_DATABASE_URL`, `DATABASE_URL`, and `AGENTRIX_REDIS_URL` were unset. Host PostgreSQL was not modified. | No approved disposable Redis or pgvector service available. |
| Redis correctness | Added test-only logs correlating consumed stream IDs with the sequence that schedules an authenticated claim. The forged/stale-hint process case now uses a persisted previous attempt ID and fencing token. | `cargo test --locked -p agentrix-worker`: 10 passed. `redis_hint_security` process test binary compiled with `--no-run`; worker/coordinator Clippy and formatting passed. | Redis process tests, hint consumption, outage/reconnect, and persisted fencing assertions were not run. |
| Load/benchmark | Added a bounded RESP2 sampler for Redis `connected_clients` and wake-stream length, with explicit server-wide scope and partial/unavailable states. It bounds response lines, bulk values, arrays, and nesting; reconnects are limited to once per second. Hint consumption remains unobserved by this load harness. | Redis-focused tests: 7 passed, 12 deselected. Combined offline effect/distributed tests: 21 passed, 1 deselected. | No Redis samples or 1,000-workflow results were collected. |
| Provider effects | Provider fixture can durably commit then drop one configured acknowledgment; the separate Rust test-support cohort records the ambiguous attempt, retries using the provider idempotency key, restarts the coordinator, and checks the provider audit. An explicit unsafe repeat probe is separate and does not cause automatic coordinator retry. | Provider behavior tests pass offline; the coordinator test-support library has 25 passing tests, including handler allowlist and loopback endpoint guard tests. | Durable PostgreSQL/provider restart cohort was not run. No duplicate-commit or recovered-effect claim is made for an end-to-end run. |
| Architecture/security review | No Redis-to-task-authority bypass was found. Redis write access remains a trusted local boundary; `XREAD COUNT` bounds entries, not total bytes. `localhost` relies on local name resolution. Fresh connections per read/publish may churn, but were not measured. | Review only. No production optimization was made without measurement. | Redis connection counts, stream growth, and backpressure under load were unavailable. |
| Acceptance/CI | CI config provides pgvector and Redis services and runs a 30-workflow M6 smoke plus a separate 10-workflow effect smoke; it also invokes ignored Redis process tests. | Configuration reviewed. | No hosted run was available; CI success remains unverified. CI does not run the required 1,000-workflow experiment or comparable polling/Redis/outage baselines. |

### Current environment blocker

The local Python/Rust database URL variables were unset and the checked ports
had no listeners. `docker --version` reported 29.9.2. `docker info` returned:

```text
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
```

The PostgreSQL installation's extension directory had no pgvector
control/library files. One task-owned native initialization command was:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\initdb.exe' -D target/m61-pg-data -U agentrix_m61 --pwfile=target/m61-pg-password.txt --auth=scram-sha-256 --encoding=UTF8
```

It did not produce a running server or a final captured error: it left
`PG_VERSION` and a zero-length `postgresql.conf`, with no `initdb`/`postgres`
process and no listener. The cause of that incomplete initialization was not
established; the partial cluster and its temporary credential files were
removed. No host
service was restarted or changed, no binaries were downloaded, and no task
credential or partial database remains.

Python 3.12's Windows Proactor loop also blocked in its loopback socket-pair
fallback while running
`test_retry_benchmark_handler_completes_deterministically_after_first_attempt`.
The bounded faulthandler trace stopped at `socket.accept` during
`asyncio.run()` loop creation, before the test handler executed. This test was
stopped and is not counted as passed; no test workaround was added.

### M6.1 verification

- `cargo fmt --all -- --check`: passed.
- `cargo clippy --locked --workspace --all-targets -- -D warnings`: passed.
- `cargo build --locked --workspace --release`: passed.
- `cargo test --locked --workspace --lib`: 30 passed, 0 failed, 0 ignored.
- `cargo test --locked -p agentrix-worker`: 10 passed, 0 failed, 0 ignored.
- `cargo test --locked -p agentrix-coordinator --features test-support --lib`: 25 passed, 0 failed, 0 ignored.
- `cargo test --locked -p agentrix-coordinator --features test-support --test redis_hint_security --no-run`: compiled; process tests not executed.
- `uv sync --locked --all-packages --all-extras --offline`: passed; 122 packages checked.
- `uv run ruff check .`: passed; `uv run ruff format --check .`: 203 files already formatted.
- `uv run mypy packages/python-sdk/src`: passed, 96 source files.
- Focused offline tests: 21 passed, 1 deselected. The deselected retry-handler case was independently reproduced as a Windows sandbox loopback socket-pair stall before handler execution.
- The full Rust/Python database-backed suites and Redis process acceptance were not run: no database URLs or database/Redis listener were available. The full M6 benchmark was not run.
- Current `uv audit --locked` could not refresh advisory data: the default cache write failed with `Access is denied`; the repository-local cache attempt retried unavailable network requests and was stopped. The last successful audit recorded above remains exit 1 with eight findings across the four known Chroma advisory IDs; release-security remains blocked.
- `git diff --check`: recorded after final documentation integration.

### Updated implementation details and limits

The real-process Redis test now waits for an observed no-work claim with the
configured maximum polling delay, reads the coordinator's new stream ID, then
asserts the worker logged consumption of that ID and a claim start bearing the
same hint sequence before checking persisted completion and worker ownership.
This test is compiled but remains ignored until disposable PostgreSQL and Redis
are available. The stale hint case likewise has not run live.

The benchmark sampler reports Redis server-wide client count (including its
own connection) and the wake stream's initial/peak/final entry length. These
values are unavailable until a live benchmark runs and are meaningful for
attribution only against a dedicated Redis instance. No p50/p95/p99,
throughput, peak-resource, connection-churn, database-growth, or Redis
performance comparison was collected in this follow-up. The prior documented
1,000-workflow command remains blocked at pgvector preflight.

The `uv audit` retry failure does not clear the previous security finding.
`PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`
remain unresolved in the last successful audit; do not infer a current clean
audit from the network/cache failure.

## M6.2 infrastructure recovery attempt — 2026-10-26 (historical)

The M6.2 live acceptance work stopped at infrastructure preflight. Docker
Desktop is installed per-user as version `4.96.3.244472` at
`C:\Users\Lenovo\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe`,
and Docker CLI is `29.9.2` with the `desktop-linux` context configured for
`npipe:////./pipe/dockerDesktopLinuxEngine`. The engine is unavailable.

### Independent M6.2 workstreams

| Workstream | Result |
|---|---|
| Infrastructure | Read-only host/runtime audit; no disposable service or credential created. Startup and WSL evidence is recorded below. |
| Redis correctness | Code review found no authority/fencing bypass; live hint consumption, outage/reconnect, and churn measurements remain unverified. |
| Distributed load | Existing 1,000-workflow command and prerequisites reviewed; no benchmark run because PostgreSQL/pgvector and Redis were unavailable. Existing harness does not provide a standalone Redis-outage profile. |
| Effect safety | Existing lost-ack cohort review found its retry is explicitly idempotent with a stable operation key; no live PostgreSQL result or provider-restart evidence was collected. |
| Security | Static review found bounded queues/timeouts and loopback restrictions; arbitrary oversized stream entries and connection churn remain unmeasured residual risks for the trusted local Redis boundary. |
| Acceptance/CI | M6 remains `IN PROGRESS`; local CI configuration is not hosted-run evidence. No roadmap status change is supported by this failed infrastructure attempt. |

Observed startup evidence:

| Check | Result |
|---|---|
| `docker desktop status` | Reports Docker Desktop is not running. |
| `docker desktop start` | Exit 1: `Failed to start Docker Desktop; starting Docker Desktop: getting launcher path: cannot find registry key "SOFTWARE\\Docker Inc\\Docker Desktop": The system cannot find the file specified.` |
| `Start-Process -FilePath 'C:\Users\Lenovo\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe' -PassThru -WindowStyle Normal` | Process exited with code 1 within the 20-second wait; no Docker Desktop window or engine appeared. |
| Docker Desktop registration | Neither `HKCU:\Software\Docker Inc\Docker Desktop` nor `HKLM:\SOFTWARE\Docker Inc\Docker Desktop` exists. No registry value was changed. |
| `docker info` | Exit 1: `failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.` |
| `wsl --status`; `wsl --list --verbose` | Both return `Wsl/E_ACCESSDENIED`. `wsl --version` succeeds and reports WSL `2.7.11.0`, kernel `6.18.33.2`. |
| Docker Desktop UI through the normal app launcher | No targetable window was exposed; no UI error text was available to capture. |

The recent Docker logs are dated 2026-10-25 and are not evidence for the
current launch attempt. They show a prior daemon reaching `running` before it
was asked to stop; they do not identify why today's executable exits. The
current evidence does not establish whether Windows virtualization features
are enabled, whether WSL access is denied by policy/ACL, or whether the missing
Docker registration is the sole startup cause. No security feature, Windows
feature, registry key, host PostgreSQL service, or Docker data was modified.

PostgreSQL 18.6 client/server binaries are installed, but no pgvector extension
files are present. No Redis-compatible server or alternative container runtime
was found. Ports 5432, 5433, 55432, 6379, and 6380 had no listeners. The test
database and Redis URL environment variables remain unset. Available free disk
space on `C:` was approximately 36.7 GiB. No disposable services, databases,
or credentials were created during this attempt.

The smallest external action needed is for a Windows administrator or the
device owner to restore the Docker Desktop per-user registration and resolve
the observed WSL access denial, without changing host PostgreSQL. Then launch
Docker Desktop interactively and confirm `docker info` succeeds. Until that
check passes, pgvector/Redis provisioning, live Redis semantics, provider
lost-ack execution, and the 1,000-completed-workflow benchmark remain blocked.
The M6 roadmap status is unchanged.

### Final M6.1 gates

- **M6 technical acceptance:** not accepted locally. Live Redis hint, restart,
  outage and fallback process tests; pgvector-backed load; at least 1,000
  completed workflows; comparable baseline profiles; durable provider
  lost-ack recovery; and full database regression remain outstanding.
- **Release security:** blocked by the four unresolved Chroma advisories.
- **Hosted CI:** unverified; workflow configuration is not run evidence.
- **Production readiness:** not assessed.

## M6.2 final live acceptance — 2026-10-26

### Verdict and infrastructure

M6 is **technically accepted locally** against the exit criteria in `ROADMAP.md`. All three comparable 1,000-workflow profiles completed, the combined crash/restart/outage profile completed, live Redis consumption and fallback were demonstrated, provider-side lost-ack idempotency was measured, and the explicit PostgreSQL fault and worker-process suites passed. This is local technical evidence only; it does not imply release-security approval, hosted CI success, or production readiness.

Disposable services were started only through the verified local `desktop-linux` Docker context and published on loopback. No host PostgreSQL service was changed. The wrappers generated isolated credentials, removed their temporary password files, and removed their task-owned containers on success and failure.

| Service | Image and verified version | Local image digest |
|---|---|---|
| PostgreSQL/pgvector | `pgvector/pgvector:pg18-trixie`; PostgreSQL 18.6, pgvector 0.8.7 | `sha256:9d9c930220cb9bf2f956d10a8f909cf9973d9672ca0278aef2c1e6facccad2e0` |
| Redis | `redis:7-alpine`; Redis 7.4.11 | `sha256:57e4255cc971b1c8d6f8a6ca283ac01bc3ecdd914273ef6bfaede87aaecd6541` |

Host: Windows 11 (build 26300), Intel Family 6 Model 154, 12 logical CPUs, 8,301,043,712 bytes reported memory; Rust 1.99.0, Cargo 1.99.0, Python 3.12.10. Raw JSON outputs remain ignored under `target/distributed/` and are not committed as large generated artifacts. Reproduce with:

```powershell
.\scripts\run_m62_acceptance.ps1 -Suite polling -Workflows 1000 -Concurrency 50 -Output target/distributed/m62-1000-polling.json
.\scripts\run_m62_acceptance.ps1 -Suite stress -Workflows 1000 -Concurrency 50 -Output target/distributed/m62-1000-redis.json
.\scripts\run_m62_acceptance.ps1 -Suite stress -Workflows 1000 -Concurrency 50 -RedisOutageAfter 500 -Output target/distributed/m62-1000-redis-outage.json
.\scripts\run_m62_acceptance.ps1 -Suite stress -Workflows 1000 -Concurrency 50 -CrashPythonWorkerAfter 250 -RestartCoordinatorAfter 500 -RedisOutageAfter 750 -Output target/distributed/m62-1000-fault-matrix.json
.\scripts\run_m62_acceptance.ps1 -Suite redis -Output target/distributed/m62-redis-lifecycle-final.json
.\scripts\run_m46_distributed_stress.ps1 -RunM461DatabaseAcceptance -SkipStress
```

### Comparable 1,000-workflow profiles

All profiles used seed 462026, 50 client concurrency, two Rust plus two Python OS worker processes (worker concurrency one), the same six deterministic workloads (`pure`, `mixed`, `langgraph`, `rag`, `retry`, `diagnostic`), one warm-up per workload excluded from measurements, diagnostics enabled, and OTLP disabled. Each run had one measured sample; these are descriptive local results, not statistically significant comparisons or capacity claims.

| Mode | Completed / failed | Duration | Throughput | Attempts / retries | PostgreSQL growth | Diagnostic growth | Peak PostgreSQL connections |
|---|---:|---:|---:|---:|---:|---:|---:|
| PostgreSQL polling | 1,000 / 0 | 593.706 s | 1.6843 workflows/s | 3,493 / 166 | 25,305,088 B | 9,773,056 B | 19 / 100 |
| Redis hints | 1,000 / 0 | 614.462 s | 1.6274 workflows/s | 3,493 / 166 | 25,460,736 B | 9,723,904 B | 21 / 100 |
| Redis outage/fallback | 1,000 / 0 | 613.628 s | 1.6297 workflows/s | 3,493 / 166 | 25,174,016 B | 9,756,672 B | 17 / 100 |

The Redis-enabled single sample was 3.38% lower throughput than polling; the outage sample was 3.24% lower. Workload latency coefficients of variation were about 47–62%, so no speedup or statistically meaningful regression is claimed. Redis did not improve measured throughput in these runs.

#### Polling latency (milliseconds)

| Workload (n) | p50 | p95 | p99 |
|---|---:|---:|---:|
| pure (167) | 14,376.29 | 27,196.94 | 27,598.28 |
| mixed (167) | 14,594.76 | 27,304.01 | 27,682.99 |
| LangGraph (167) | 14,417.39 | 27,097.72 | 27,753.44 |
| RAG (167) | 14,668.49 | 27,252.53 | 27,825.36 |
| retry (166) | 18,763.26 | 29,199.12 | 31,724.50 |
| diagnostic (166) | 16,716.55 | 27,447.01 | 29,994.50 |

#### Redis latency (milliseconds)

| Workload (n) | p50 | p95 | p99 |
|---|---:|---:|---:|
| pure (167) | 15,368.43 | 28,271.24 | 29,027.08 |
| mixed (167) | 15,250.28 | 28,203.32 | 29,214.25 |
| LangGraph (167) | 14,728.45 | 28,128.33 | 29,190.86 |
| RAG (167) | 14,975.21 | 28,259.03 | 29,358.45 |
| retry (166) | 19,123.90 | 30,613.25 | 32,660.20 |
| diagnostic (166) | 17,090.13 | 28,701.79 | 31,099.87 |

#### Redis outage/fallback latency (milliseconds)

| Workload (n) | p50 | p95 | p99 |
|---|---:|---:|---:|
| pure (167) | 14,938.49 | 27,699.17 | 29,029.91 |
| mixed (167) | 15,252.77 | 27,922.17 | 29,163.65 |
| LangGraph (167) | 14,795.88 | 27,458.66 | 28,638.74 |
| RAG (167) | 14,929.39 | 27,581.67 | 28,740.77 |
| retry (166) | 18,888.98 | 30,981.56 | 32,258.26 |
| diagnostic (166) | 17,188.29 | 28,862.01 | 30,415.12 |

### Redis, outage, and backpressure evidence

The live Redis security suite passed 3/3 tests and the lifecycle acceptance passed 1/1. It correlated a consumed stream ID with the worker sequence that triggers an authenticated PostgreSQL claim. Duplicate, forged, stale, and delayed hints did not authorize work; PostgreSQL claims still enforced owner, attempt, generation, and fencing checks. The lifecycle test exercised idle response, outage fallback, Redis restart, coordinator restart, and worker restart/re-registration.

The polling-only profile had no Redis configured. The Redis profile sampled 0 collection errors, 3 initial/3 final clients and 4 peak clients (including the harness sampler), and stream length 27 initially, 1,024 peak/final, delta 997. The outage profile sampled 1,174 Redis observations with 101 collection errors during outage; its Redis metrics are partial, not continuous through the outage. Its threshold was 500, rounded to the batch boundary (actual submitted count 550). The wrapper verified Redis `PING` failed and a persisted PostgreSQL attempt began 136 ms after the recorded outage start. Redis client and stream measurements are server-wide on a dedicated test instance; they do not count per-client reconnects.

The coordinator publisher queue has capacity one and uses non-blocking `try_send`; a new unit test filled the queue, sent an extra hint, and verified the bounded queue retained only one item without blocking. The stream is trimmed to 1,024 entries. The real-process slow-worker test occupied one Rust worker with a 5-second handler, then verified a quick unrelated workflow completed on the other worker while the slow attempt remained running. PostgreSQL pool contention tests also passed. Exact dropped-hint counts and publisher queue depth are not exported; no such metrics are claimed.

### Combined crash/restart/outage profile

`m62-1000-fault-matrix.json` passed with 1,000 completed and 0 failed, using all four worker processes. It injected a Python worker crash after the 250 threshold, coordinator restart after 500, and Redis outage after threshold 750. The outage was triggered at batch submission 800; the wrapper verified Redis was down, then observed a persisted PostgreSQL claim 934 ms after the outage marker. The restarted coordinator was ready in 284.95 ms. The run recorded 3,495 attempts and 168 retries; duplicate accepted terminal results and diagnostic attribution mismatches were both zero. RAG evaluation and LangGraph spans were persisted.

Per-workload fault-profile latency (n is 166 or 167) was: pure p50/p95/p99 25,123.51/56,849.21/67,174.25 ms; mixed 26,186.31/56,936.58/67,733.72 ms; LangGraph 23,415.06/56,855.14/67,841.43 ms; RAG 23,594.88/56,994.67/68,045.15 ms; retry 27,310.24/57,659.62/66,198.52 ms; diagnostic 28,601.91/58,647.30/67,308.92 ms. Coefficients of variation were 58–68%. Recovery behavior is evidenced by completed workflows, attempts, fencing, and process tests, but Python-worker recovery latency and end-to-end workflow recovery latency remain unavailable in the benchmark hook. Do not infer them from coordinator readiness or unrelated timestamps.

The first combined fault run failed when a Python worker exited with `httpx.ReadError` on `/tasks/{attempt}/start` during coordinator restart. At the concurrency limit, the worker runtime called `task.result()` without handling an assignment transport exception, unlike its normal completion path. The worker now logs that assignment failure and continues. A regression test reproduces a lost start acknowledgment at the concurrency limit; the repeated 1,000-workflow fault profile and full Python suite passed after the fix.

### Effect idempotency

The separate local Rust/provider cohort passed 10/10 workflows after a coordinator restart. It recorded 11 provider invocations, 10 committed effects, 1 lost acknowledgment, 1 idempotent replay, and 0 duplicate committed effects. For the lost-ack operation, the provider had committed once before restart; PostgreSQL recorded the first attempt as `AMBIGUOUS`/operation `UNKNOWN`, and the recovered attempt used fencing token 2 and completed as confirmed applied. The explicit unsafe-repeat probe recorded 2 invocations, 2 commits, and 1 duplicate commit. It was invoked only by the acceptance fixture; the coordinator did not automatically repeat an ambiguous effect. Remote Python effectful handlers remain unsupported. This does not establish universal exactly-once execution.

### Resource sampling, regressions, and independent gates

Peak sampled aggregate RSS by process group (coordinator / Rust workers / Python workers, MiB) was:

| Profile | Coordinator | Rust workers | Python workers |
|---|---:|---:|---:|
| PostgreSQL polling | 31.3 | 21.4 | 9.9 |
| Redis hints | 32.1 | 23.3 | 9.8 |
| Redis outage/fallback | 32.3 | 24.1 | 10.6 |
| Combined fault profile | 31.6 | 24.2 | 10.7 |

These are periodic 100 ms samples; short-lived spikes may be missed. The fault-profile sampler recorded 8,200 collection errors across 9,629 ticks, with two coordinator and two Python process IDs across restarts; the cause of each error is not confirmed. Python CPU was reported as 0 by the sampler and is not interpreted as zero actual CPU. Normal profiles had no process-sampler collection errors. PostgreSQL peak connections were 16–21 of 100. Redis stream length and client counts are above.

| Verification | Result |
|---|---|
| `cargo fmt --all -- --check` | Passed |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | Passed |
| `cargo test --locked --workspace` with disposable `AGENTRIX_TEST_DATABASE_URL` | 192 passed, 14 ignored; the queue-saturation unit test was added afterward and passed separately |
| `cargo build --locked --workspace --release` | Passed |
| PostgreSQL resilience | 6 passed, including pool acquisition timeout, slow statement timeout, transaction contention/deadlock and recovery |
| Explicit fault-injection process suite | 8 passed |
| Explicit worker process acceptance | 2 passed, including slow-worker isolation and worker restart/reconnect |
| Redis hint security/lifecycle suites | 3 + 1 passed |
| Redis bounded publisher queue saturation | 1 passed after the workspace run |
| OTLP batch-bound tests | 2 passed |
| Python regression | 463 passed; Ruff, format and mypy passed |
| Locked dependency audit | Attempted; current run could not query OSV due DNS `No such host is known` for `https://api.osv.dev/v1/querybatch` |
| Hosted CI | Unverified; no hosted run was observed |

The last successful locked audit remains the source for advisory findings: it reported eight findings across the four known Chroma advisory IDs `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`. They remain unresolved and release-security approval remains blocked. This current `uv audit --locked` attempt is **unverified**, not clean. Production readiness was not assessed.

The initial direct `cargo test --locked --workspace` invocation, outside the disposable-service wrapper, failed three database-gated `console_api` tests because `AGENTRIX_TEST_DATABASE_URL` was unset. The full workspace run with the wrapper-provided disposable database passed as shown above. The first full wrapper run also stopped at a Ruff line-length diagnostic; formatting was applied and the complete wrapper was rerun successfully. These setup/check failures are recorded here rather than counted as passing runs.

On this Windows host, an additional sandboxed run of the Python lost-start-ack regression stalled before entering the test body. Pytest's faulthandler located it in `ProactorEventLoop._make_self_pipe` -> `socket.socketpair` -> loopback `accept`. A minimal `WindowsSelectorEventLoopPolicy` probe also stalled, so no test-only event-loop-policy change was made. Running the same focused test with local loopback access allowed passed (1 passed, 3 deselected); the complete Python regression had already passed with 463 tests.
