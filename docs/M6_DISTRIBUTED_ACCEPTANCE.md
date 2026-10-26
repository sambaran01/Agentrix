# M6 distributed workers and benchmarking acceptance

**Status: in progress; local technical acceptance is not met.** This report is
limited to evidence collected on 2026-10-26. The checked-in M6 scope remains the
single milestone defined in `ROADMAP.md`.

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
