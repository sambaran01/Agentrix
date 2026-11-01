# M11.4.3 Execution Environment Acceptance

**Assessment date:** 2026-11-02

**Verdict:** PASS — local development runtime and focused execution acceptance completed. Release security, hosted CI, and production readiness remain separate gates and are not approved by this result.

## Scope and safety

This follow-up restores authorized command access, provisions a disposable PostgreSQL runtime, and verifies the development coordinator/worker execution path requested by M11.4.3. It does not alter the Windows PostgreSQL service, historical coordinator on port 8080, historical Studio ports 5173/8765, native PostgreSQL data directories, vault keys, shared ACLs, global PATH, or Docker named-pipe permissions. No paid inference provider was called.

The ordinary restricted command context could not access Docker Desktop's named pipe. Commands requiring Docker or loopback service access were run through the supported authorized Windows execution path. This was an execution-context restriction; no Docker pipe or filesystem permissions were changed. Git write access was available for the authorized commit/push process.

## PostgreSQL diagnosis and recovery

The native PostgreSQL 18.6 installation still reports SQLSTATE `58P01` and `could not access file "plpgsql": No such file or directory` during PL/pgSQL function creation. The matching `plpgsql.dll`, control file, and SQL extension file exist. The Windows loader root cause remains **unproven**; the evidence does not establish a missing transitive DLL, wrong path, architecture mismatch, or permissions defect. No speculative native repair was attempted.

Instead, the development runtime uses a separate loopback-only PostgreSQL container:

| Item | Verified value |
|---|---|
| Docker CLI / engine access | Docker CLI 29.9.2; engine reachable from authorized user session |
| Container | `agentrix-m1143-postgres` (`dd8108d13a54` at final inspection) |
| Image | `pgvector/pgvector:0.8.7-pg18` |
| Image digest | `sha256:c29f30688a9ad961691bdf0ec1650717cc132a5814619d80f80463d6e4c42e47` |
| Host binding | `127.0.0.1:5433` to container port 5432 |
| Persistent volume | `agentrix-m1143-postgres-data-1d41e15da44a` |
| Database / role | `agentrix_dev` / `agentrix_app` |
| PostgreSQL | 18.6, Debian 18.6-1.pgdg12+2, x86_64 |
| Extensions | PL/pgSQL 1.0; pgvector 0.8.7 |

The application role successfully connected to `agentrix_dev`. A temporary PL/pgSQL function returned `42`; a temporary PL/pgSQL trigger changed an inserted `41` to `42`; the transaction was rolled back. `CREATE EXTENSION vector` succeeded, and vector insertion, similarity query, and index checks passed. One initial administrative probe assumed a `postgres` role and failed because this container provisions only the app role; it did not modify the database. Subsequent checks used `agentrix_app` and succeeded.

SQLx migrations 1 through 19 completed successfully. All 19 rows in `_sqlx_migrations` have `success=true`. The M7 operator, worker-authentication, and vault schema were present. No migration history was manually changed and no historical application data was copied.

## Coordinator and worker

| Component | Verified state |
|---|---|
| Coordinator | PID 16060, `target/release/agentrix-coordinator.exe`, listener `127.0.0.1:8081` |
| Liveness / readiness | `/health/live` and `/health/ready` returned HTTP 200; readiness status `ready` |
| Console health | `/v1/console/health` reported coordinator, PostgreSQL, pgvector, Redis, and Python-worker components healthy |
| Python worker | Active process tree: `uv.exe` 7464 → `agentrix.exe` 16656 → Python 8576 → Python 10888 |
| Registration | One healthy Python worker, worker `70d4f6c9-de5c-42a2-80c9-9f00abc5ef45`, generation 6, one execution slot |
| Trusted handlers | Four M11 BYOK workflow handlers registered |
| Rust workers | None registered in this runtime |

Worker registration used the configured per-worker token map. No authentication bypass or historical worker token was used. An earlier worker generation remained registered until its lease expired; the new worker registered as generation 6 after that lease transition.

## Real execution and replay evidence

All executions used the local deterministic OpenAI-compatible fixture. Its API key and operator/worker tokens remain in ignored, user-only files under `target/agentrix-dev/`; no secret values are included here.

| Scenario | Persisted ID | Result and provider evidence |
|---|---|---|
| Four-node BYOK workflow | `204c8a57-ddfa-4fa3-9fd4-5bae1b9b985d` | Input → prompt template → managed model call → output completed. Provider count changed 0 → 1. |
| Strict replay | `6b675f7d-6f61-4c8e-999b-6d51a85787f9` | Four replay steps completed with matching output; provider count did not increase. |
| Lost acknowledgment | `ad2883ae-a904-416a-a1f2-5b1d912d61b3` | Fixture committed the provider request and dropped its acknowledgment; durable state preserved uncertainty and operator-controlled recovery. |
| Worker crash after provider acceptance | `9b78f1cd-2166-489f-9122-0b2b6be3e274` | Inference attempt `740c82b1-19b6-45d7-adec-14dfb02ead32` remained `OUTCOME_UNKNOWN`; no automatic redispatch occurred. An explicitly authorized replacement succeeded and the recovery audit persisted. |

After the coordinator restart, all four workflow IDs remained queryable and terminal as `COMPLETED`. The original ambiguous attempt remained unchanged. The replacement was returned by the current API. Strict replay added zero provider requests. The browser acceptance previously verified the workflow, replay, and recovery evidence across refresh/reload; browser screenshots and logs remain in ignored task artifacts.

## Redis and polling fallback

The existing isolated Redis instance was reused rather than recreated:

| Item | Observation |
|---|---|
| Container / image | `agentrix-m62-redis-9e48f1dff24444e0b2a04d0463ba8ccf`, `redis:7-alpine` |
| Version | Redis 7.4.12 |
| Host binding | `127.0.0.1:60007` |
| Live acceptance | Four real-process checks passed: three hint-security/consumption tests and one outage/restart lifecycle test |
| Positive consumption proof | Acceptance correlated the newly published stream ID to worker-side consumed-hint evidence and then to an authenticated PostgreSQL claim; workflow completion alone was not used as proof |
| Adversarial/failure cases | Duplicate, forged, and stale hints; unreachable Redis; polling fallback; Redis recovery; coordinator restart; worker restart |
| Final snapshot | One connected Redis client; stream `agentrix:work:wake:v1` had 518 entries with application trim target 1024; used memory 1,224,104 bytes; RSS 8,929,280 bytes |

Publisher queue capacity is one, command timeout is 500 ms, and stream append uses `MAXLEN 1024`. PostgreSQL still authorizes every task claim and result. Redis hints cannot assign work or bypass worker authentication, leases, or fencing. The Redis server had `maxmemory=0` and no Docker memory limit; total Redis memory is therefore not hard-bounded by this local container. The observed connection count is a point-in-time sample, not a peak. Redis outage did not block durable execution. No Redis performance improvement is claimed.

## Concurrency benchmark

The reproducible command is in [Development Runtime](DEVELOPMENT_RUNTIME.md). The harness uses the same four-step workflow and deterministic local provider, seed 1143, 30 measured workflows and 3 warmups at each client concurrency (1, 5, 10), 50 ms polling, one coordinator, one Python worker, and the same machine. The two recorded runs were sequential rather than randomized; their database starting sizes differed. Results are descriptive and do not establish statistically meaningful Redis performance differences.

| Mode | Concurrency | Completed / failed | Throughput (workflows/s) | E2E p50 / p95 / p99 (ms) |
|---|---:|---:|---:|---:|
| PostgreSQL polling | 1 | 30 / 0 | 0.4917 | 1,166.5 / 2,202.8 / 25,486.1 |
| PostgreSQL polling | 5 | 30 / 0 | 0.4998 | 6,566.6 / 25,528.8 / 25,677.5 |
| PostgreSQL polling | 10 | 30 / 0 | 0.4992 | 12,107.7 / 33,150.6 / 33,820.7 |
| Redis hints | 1 | 30 / 0 | 0.4999 | 740.8 / 1,174.1 / 37,954.7 |
| Redis hints | 5 | 30 / 0 | 0.5001 | 3,733.5 / 41,340.7 / 41,429.1 |
| Redis hints | 10 | 30 / 0 | 0.4998 | 7,430.5 / 45,127.3 / 45,132.3 |

Each mode made 99 fixture requests: 90 measured workflows and 9 warmups. Retries were zero in all six profiles. Database growth was 2,752,512 bytes during the polling run and 2,834,432 bytes during the later Redis run. Persisted worker-claim delay at concurrency 10 was p50/p95 10,878.8/32,032.3 ms for polling and 6,561.7/44,386.3 ms for Redis. Provider request latency p50 was 47 ms and 46 ms respectively. Per-transaction persistence latency is unavailable in the existing evidence and was not inferred.

The first Redis benchmark invocation stopped during its initial PostgreSQL-size query because no process-local `PGPASSFILE` had been set. It submitted no workflow and made no provider request. The recorded rerun used the ignored development passfile and completed all three profiles.

The measured throughput stayed near 0.5 workflows/s in both modes. At concurrency 5 and 10, Redis had lower p50 but higher p95 and p99. Concurrency-1 p99 also contains a large outlier in each run. These small single-run samples are variable and do not support a claim that Redis improves throughput or tail latency.

Host: Windows 11 build 26300, AMD64, Python 3.12.10, 12 logical CPUs, 8,301,043,712 bytes reported RAM. At concurrency 10, sampled coordinator mean CPU was 22.39% (polling) and 18.03% (Redis); peak aggregate RSS was 11.79 MiB and 29.22 MiB. Python-worker mean CPU was 6.27% and 5.66%; peak aggregate RSS was 29.66 MiB and 87.65 MiB. These are process-tree samples at 100 ms intervals and not machine-wide utilization or capacity guarantees. The benchmark's raw JSON is retained locally under ignored `target/distributed/` paths.

## Regression and browser checks

| Check | Result |
|---|---|
| Rust workspace tests, serialized against isolated `agentrix_test_m1143` | 265 passed, 0 failed, 16 ignored |
| Explicit live Redis acceptance | 4 passed; tests intentionally requiring external services remain ignored in generic Cargo runs |
| Rust formatting | `cargo fmt --all -- --check` passed |
| Rust Clippy | `cargo clippy --locked --workspace --all-targets -- -D warnings` passed in the Visual Studio developer environment with process-local `AWS_LC_SYS_NO_ASM=1` and one Cargo build job |
| Python | 1,262 passed, 16 skipped, 9 deselected |
| Python dependency setup | `uv sync --locked --all-packages --all-extras` passed; resolved 100 packages and checked 98 |
| Ruff | `uv run ruff check .` and `uv run ruff format --check .` passed; 424 files checked |
| mypy | `uv run mypy packages/python-sdk/src` passed for 130 source files |
| Dependency audit | `uv audit --locked` exited 0 and found no known vulnerabilities or adverse project statuses in 98 packages in the current Python lock. The first restricted attempt could not write uv's interpreter cache; the authorized rerun succeeded. |
| Frontend | Typecheck, lint, production build passed; Vitest 282 passed across 34 files |
| Browser acceptance | Real local browser acceptance passed for BYOK workflow, replay, recovery audit, refresh/reload, and secret non-exposure |

One initial parallel Cargo workspace run hit a coordinator-start readiness failure while concurrent database tests exhausted the small test database's connection budget. The isolated restart test then passed, and the serialized full Rust run passed. The release coordinator binary was reused from the verified release build; no production Rust source changed in this follow-up. The Python audit result does not approve release security or assess Rust advisories. Chroma is not installed by the current locked Python environment; this does not establish that a separately reintroduced Chroma integration is secure. Hosted CI remains unverified and production readiness was not assessed.

## Reproduction artifacts and cleanup

The benchmark runner is `benchmarks/performance/run_m11_byok.py`; benchmark raw output, private configuration, provider counters, process logs, browser screenshots, and test output are kept under ignored `target/` paths. Credentials and raw private artifacts are not part of this documentation change. `git check-ignore` confirmed the development environment, worker environment, PostgreSQL passfile, operator token, provider configuration, and benchmark outputs are ignored.

The PostgreSQL container and all development services were left running for the requested development stack. The task-created PostgreSQL volume was not removed. Historical services and the pre-existing Redis container were left untouched. Browser captures are in ignored `target/agentrix-dev/m11-evidence/`: `m11-byok-completed.png`, `m11-byok-validated.png`, `m1122-ambiguous-recovery.png`, `m1122-recovered-completed.png`, and `m1143-crash-recovery-completed.png`.

## Independent gates

- **M11.4.3 local runtime acceptance:** PASS for the isolated PostgreSQL, PL/pgSQL, pgvector, migrations, coordinator, authenticated worker, BYOK workflow, strict replay, crash recovery, Redis fallback, benchmark, regression, and browser evidence listed above.
- **Native PostgreSQL repair:** unresolved; a separate working PostgreSQL runtime provides the validated path without changing the shared installation.
- **Release security:** not approved by this local acceptance. Current Python audit is clean for its 98 locked packages; broader Rust and optional integration review remains separate.
- **Hosted CI:** unverified; no hosted run result was observed in this task.
- **Production readiness:** not assessed.
