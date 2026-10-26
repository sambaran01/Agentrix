# Benchmark methodology — planned M6

## Hypothesis
Agentrix can execute and recover many workflows under injected failures while avoiding unintended duplicate **committed effects for operations protected by supported idempotency mechanisms**.

## Workload
1,000 workflows through the Rust/Tokio coordinator and Python workers using a fixed published workflow definition, simulated LLM/tool latency, known state, and deterministic fault schedule. PostgreSQL is durable state; Redis Streams is included only for M6 coordination. Publish concurrency, seed, retry policy, payload sizes, and worker counts. Exercise reads, idempotent writes, and explicitly unsafe writes across the separate cohorts described below to demonstrate the limit of guarantees.

The M6 implementation keeps remote Python workers pure. A separate local Rust
effect cohort may exercise simulated idempotent and unsafe writes against an
independent provider audit. Report its workload, sample count, and results
separately from the 1,000-workflow Python-worker load; neither cohort may stand
in for an unrun experiment in the other. The owner approved this split on
2026-10-25 (ADR-039).

## Fault matrix
Worker termination before tool dispatch, during execution, after provider commit/before ack; coordinator restart; duplicate delivery; tool 429/500; timeout before and after commit; delayed approval (when M4 exists).

## Metrics
Completion/failure rates; p50/p95/p99 end-to-end latency; throughput; queue wait; recovery latency; CPU/RAM/disk; attempt count; committed-effect count; number of ambiguous outcomes; token use and **estimated** model cost.

The distributed harness samples per-process RSS and cumulative CPU every 100 ms
using the locked development-only `psutil` dependency. It reports the highest
sampled RSS and CPU-time deltas per process/role; short-lived peaks between
samples may be missed. This does not measure disk peak. Queue wait, token use,
and cost remain unavailable unless a workflow persists unambiguous source data.

For an M6 Redis run, pass `--redis-url` or set `AGENTRIX_REDIS_URL` and include
`--require-redis`. The harness validates loopback scope, performs a bounded
Redis `PING`, passes the URL to the coordinator and Rust workers, and records
the enabled mode without storing credentials in the report. Omitting Redis is
an explicit PostgreSQL-polling-only run and cannot satisfy M6 Redis acceptance.

## Baselines
- Same workflow run sequentially without coordinator.
- Same coordinator without faults.
- Faulted coordinator with and without provider idempotency, where safe to simulate.
Do not compare incomparable workloads or invent a Temporal/LangGraph benchmark without equivalent setup.

## Method
Warmup; repeat runs; capture hardware/OS, stable Rust toolchain and crate versions, Python/runtime and worker-protocol versions, PostgreSQL and Redis configuration, worker count, seeds, raw event logs, and confidence intervals/dispersion. Keep the result reproducible with scripts and exact commands. Identify failures and limitations. Do not make performance claims from language choice alone.

## Safety assertion
Count provider-side committed effects from simulator/provider audit, **not just Agentrix tool invocation logs**. For operations without idempotency or reconciliation, report ambiguous states and possible duplicates instead of claiming zero duplicates.

## Publication gate
No benchmark number in README until run artifacts and methodology are checked into an appropriate benchmark evidence location.
