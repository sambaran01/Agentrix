# M10B bounded worker soak profiles

This note documents how to reuse the existing distributed stress harness for
small local soak profiles. It is run guidance, not acceptance evidence. The
Campaign B measurement window and disposable PostgreSQL URL are owned by the
root runner; no services or measurements were started while preparing it.

## Configuration

The harness keeps its previous defaults: 2 Rust workers, 2 Python workers,
pool size 32, and error-only logging. Explicit Campaign B flags allow 1–64
workers per runtime, a PostgreSQL pool size of 1–100, `trace` through `error`
logging, and sustained durations from 600 through 1800 seconds. The same six
existing stress workloads remain enabled. Values are applied to the coordinator
(`AGENTRIX_DATABASE_POOL_SIZE`, `AGENTRIX_LOG_LEVEL`) and Rust workers
(`RUST_LOG`). Logs remain enabled; the default just keeps the prior error level.

Example 30-minute constrained profile; use the exact disposable DSN supplied by
the measurement owner and a unique run ID:

```powershell
uv run python benchmarks/distributed/run_stress.py `
  --database-url $env:AGENTRIX_DURABLE_TEST_DATABASE_URL `
  --run-id 012345abcdef `
  --duration-seconds 1800 `
  --concurrency 10 `
  --rust-workers 1 `
  --python-workers 1 `
  --worker-concurrency 2 `
  --database-pool-size 8 `
  --log-level info `
  --preserve-logs `
  --output target/m10b/workers-1x1.json
```

Run with a different 12-character lowercase hex ID for each profile. A supplied
ID names only `agentrix_m46_stress_<run-id>`; without it the harness retains its
random ID behavior. The harness creates and drops only that isolated schema.
`--preserve-logs` copies the harness's already-sanitized coordinator and worker
logs beside the report so INFO diagnostics survive temporary-directory cleanup.

## Evidence interpretation

The JSON report records pool size, log level, actual launched worker process
counts, registered worker count, per-worker persisted attempts, and the existing
Rust/Python participation invariants. The expected/used counts derive from the
requested worker-ID sets, including the supported 1+1 topology; an unused
requested worker fails the invariant. In a 1+1 run, participation proves each
role claimed work, not fairness among peers. For a later 2+2 comparison, use the
per-worker attempt counts alongside identical workload, concurrency, worker
concurrency, pool, logging, warmup, and duration settings. Raw attempt totals
mix roles and retry workloads, so they are descriptive load observations rather
than a fairness guarantee.

`persisted_first_step_queue_wait_latency` uses PostgreSQL's workflow creation
timestamp and the first persisted attempt's start timestamp for step ordinal 0.
It excludes later DAG steps, whose readiness time is not persisted as an
authoritative queue-entry boundary. `lease_expired_attempt_count` counts only
persisted `LEASE_EXPIRED` outcome categories. These measurements do not imply
exactly-once effects.

Completed-workflow end-to-end latency percentiles include completed samples
only. Failed elapsed times are reported separately under
`failed_elapsed_latency_by_workload`; submission attempts, accepted workflow
IDs, failed submissions, failed accepted workflows, and both failure rates are
separate report fields. Completed throughput continues to divide completed
workflow count by measured duration. These cohort distinctions change report
methodology, not coordinator behavior.

## Status

No soak result, worker-fairness claim, throughput claim, or resource-capacity
claim is recorded here. Compare the 1+1 and 2+2 profiles only if the measurement
owner's resource window permits both; otherwise report the unavailable
comparison explicitly. Keep the Campaign A durability, fencing, diagnostic
attribution, retry, RAG, and graph-trace invariant checks enabled in every run.
