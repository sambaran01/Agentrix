# Benchmark methodology — planned M6

## Hypothesis
Agentrix can execute and recover many workflows under injected failures while avoiding unintended duplicate **committed effects for operations protected by supported idempotency mechanisms**.

## Workload
1,000 workflows through the Rust/Tokio coordinator and Python workers using a fixed published workflow definition, simulated LLM/tool latency, known state, and deterministic fault schedule. PostgreSQL is durable state; Redis Streams is included only for M6 coordination. Mix reads, idempotent writes, and explicitly unsafe writes to demonstrate the limit of guarantees. Publish concurrency, seed, retry policy, payload sizes, and worker counts.

## Fault matrix
Worker termination before tool dispatch, during execution, after provider commit/before ack; coordinator restart; duplicate delivery; tool 429/500; timeout before and after commit; delayed approval (when M4 exists).

## Metrics
Completion/failure rates; p50/p95/p99 end-to-end latency; throughput; queue wait; recovery latency; CPU/RAM/disk; attempt count; committed-effect count; number of ambiguous outcomes; token use and **estimated** model cost.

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
