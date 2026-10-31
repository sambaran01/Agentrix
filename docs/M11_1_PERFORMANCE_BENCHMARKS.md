# M11.1 Performance Benchmarks

**Status: NOT TESTED.**

The new schema and owner-bound submission path were not built or exercised against a running test coordinator. No performance figures are claimed.

| Metric | Result | Evidence |
|---|---:|---|
| Submission latency | — | NOT TESTED |
| Typed reference resolution | — | NOT TESTED in this revision |
| Credential resolution | — | Runtime path not implemented |
| Inference admission overhead | — | Runtime path not implemented |
| Worker pickup / durable output | — | Four-node LLM workflow not executed |
| End-to-end deterministic workflow | — | NOT TESTED |

No paid provider traffic was generated. For a reproducible benchmark after runtime completion, run at least 30 coordinator-backed offline fixture workflows against an isolated migrated PostgreSQL schema, record per-run submit/claim/complete timestamps, and report p50/p95/p99 plus failure count. Keep live provider benchmarks out of the workload.
