# M11 Performance Benchmarks

**Status: NOT TESTED.**

No current-revision performance measurements are claimed. The coordinator
typed-reference path has not been benchmarked against PostgreSQL, and no
browser instrumentation or worker workload was run for this slice.

| Metric | Result | Evidence status |
|---|---:|---|
| Reference resolution overhead | — | NOT TESTED |
| Per-attempt output/input persistence | — | NOT TESTED |
| Workflow submission / scheduling / pickup | — | NOT TESTED |
| Deterministic workflow latency / throughput | — | NOT TESTED |
| Credential lookup/decryption/routing | — | NOT TESTED; runtime path absent |
| RAG retrieval latency | — | NOT TESTED in this revision |
| Canvas status update / 256-node interactions | — | NOT TESTED |

The coordinator PostgreSQL integration suite now passes against the isolated
`agentrix_test_m11` database, but it did not collect latency measurements. The
credential resolver and durable model node do not exist yet, so those metrics
cannot be measured on the current revision. Do not compare these blank
measurements with previous campaign values; methodology and environment have
not been matched.
