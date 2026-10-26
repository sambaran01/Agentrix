# M6.2 final acceptance checklist — 2026-10-26

## Completed evidence

- [x] Verified local Docker `desktop-linux` and disposable PostgreSQL/pgvector + Redis. PostgreSQL 18.6/pgvector 0.8.7; Redis 7.4.11. No host PostgreSQL changes; wrappers removed task-owned containers and temporary credentials.
- [x] Live Redis security/lifecycle acceptance: 3 hint-security tests and 1 lifecycle test passed, including consumed stream ID -> worker sequence -> authenticated PostgreSQL claim, duplicate/forged/stale/delayed hints, idle response, outage, Redis restart, coordinator restart, and worker restart.
- [x] Polling, Redis-enabled, and Redis-outage comparisons each completed 1,000/1,000 with zero failures. Raw artifacts: `target/distributed/m62-1000-polling.json`, `m62-1000-redis.json`, `m62-1000-redis-outage.json`.
- [x] Combined 1,000-workflow fault matrix passed with Python worker crash, coordinator restart, and Redis outage; all 4 worker OS processes participated. Raw artifact: `target/distributed/m62-1000-fault-matrix.json`.
- [x] Provider-side lost-ack cohort: 10/10 workflows, 11 provider invocations, 10 committed effects, one lost ACK, one idempotent replay, zero duplicate commits; explicit unsafe repeat observed two commits/one duplicate. Artifacts: `target/distributed/m6-effect-cohort.json` and `.provider-audit.jsonl`.
- [x] PostgreSQL resilience: 6 passed; process fault injection: 8 passed; worker process acceptance: 2 passed, including a 5s slow handler with unrelated quick work completing on the other worker.
- [x] Bounded publisher queue test passed: capacity-one queue drops an extra wake hint without blocking. Stream capped at 1,024 entries; client counts and PostgreSQL connections sampled under load.
- [x] Rust workspace: 192 passed, 14 marked ignored in generic run. Fault injection (8), worker process (2), Redis hint security (3), and Redis lifecycle (1) acceptance tests were run explicitly. The newly added queue-saturation test passed separately (1); OTLP batch-bound tests passed (2).
- [x] Python regression: 463 passed. Ruff check, Ruff format, and mypy passed. Release Rust build passed.
- [x] Updated roadmap and acceptance report from verified local results. M6 local technical acceptance is recorded as passed.

## Remaining limitations and independent gates

- Python-worker and workflow recovery latency fields remain unavailable; do not infer them from coordinator readiness. Coordinator readiness was directly measured at 284.95 ms in the combined fault run.
- Fault-profile process sampler recorded 8,200 collection errors in 9,629 ticks. Periodic CPU/RSS samples are incomplete; Python CPU was reported as 0 and is not interpreted as zero actual CPU. Normal profiles had zero process-sampler errors.
- Windows sandboxed Python test startup can stall before the test body in Proactor loopback `socketpair` setup (`socket.accept`); the Selector policy probe did not resolve it. The focused lost-start-ack test passed 1/1 when local loopback access was allowed. No event-loop semantics were changed.
- Redis queue depth and exact dropped-hint counts are not exposed. The live outage profile's Redis samples are partial by design (101 collection errors while Redis was down).
- Polling/Redis/outage were one sample each with high latency coefficients of variation; no statistical significance or Redis speedup is claimed.
- `uv audit --locked` was attempted but current OSV refresh failed DNS (`No such host is known` for `api.osv.dev/v1/querybatch`). The last successful audit's four Chroma advisory IDs remain unresolved; release security is blocked.
- An initial direct workspace test invocation without the disposable database wrapper failed three database-gated console API tests because `AGENTRIX_TEST_DATABASE_URL` was unset; the wrapped full workspace run then passed. The first wrapper run stopped on one Ruff line-length diagnostic; it was corrected and the full wrapper rerun passed.
- Hosted CI is unverified. Production readiness is not assessed.

## Final status

M6 is **technically accepted locally** per the ROADMAP exit criteria. Release-security approval, hosted CI verification, and production readiness remain separate and are not accepted by this local evidence. Do not start M7.
