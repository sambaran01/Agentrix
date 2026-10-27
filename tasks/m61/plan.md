# M6.1 Infrastructure Remediation and Acceptance Plan

**Status:** blocked for live acceptance by unavailable Redis and pgvector infrastructure. M6 remains in progress; this plan does not change the roadmap scope.

## Exact M6 exit criteria

The checked-in `ROADMAP.md` defines one M6 milestone: Redis Streams coordination with PostgreSQL as truth, horizontal worker claims, duplicate-delivery tests, backpressure, a load generator, a 1,000-workflow fault/restart experiment, baseline comparisons, and CI gates. Exit evidence must report completion, throughput, recovery, p95/p99 latency, peak resources, and provider-audited duplicate committed effects for supported idempotent tools, including failures and limitations.

## Audit

### Implemented

- PostgreSQL transactions own workflow state, task claims, leases, attempts, results, and fencing.
- Rust workers can consume optional payload-free Redis Stream wake hints and still claim through authenticated HTTP.
- Publisher queue and publisher-side stream trimming, worker read count/block/timeout, reconnect delay, and polling fallback are bounded in code.
- Distributed stress harness, sampled process and PostgreSQL connection metrics, fault hooks, separate provider-effect cohort, benchmark tests, and an M6 CI smoke job exist.
- Current M6 acceptance evidence and explicit limitations are in `docs/M6_DISTRIBUTED_ACCEPTANCE.md`.

### Missing evidence

- No real Redis duplicate/forged/delayed/stale/restart/reconnect suite has completed.
- Existing forged-hint test may pass through PostgreSQL polling and does not prove hint consumption.
- No 1,000 completed-workflow fault/restart experiment or comparable polling/Redis/outage measurements exist.
- Effect smoke recovered confirmed effects but did not force lost acknowledgment, duplicate invocation, or provider idempotency replay.
- Redis connection counts, stream growth, backpressure under load, and provider duplicate commits under redelivery are unmeasured.
- Current Redis reads bound entry count, not bytes from another local Redis writer; per-publish/per-read connection creation may churn under load.

### Infrastructure observed

- Docker CLI 29.9.2 exists; Docker daemon pipe is absent.
- Podman and other checked container runtimes are unavailable; WSL returns `Wsl/E_ACCESSDENIED`.
- PostgreSQL 18.6 binaries are installed, but no pgvector extension files are present.
- No Redis/Valkey/Memurai server or Redis listener is available.
- The current user process is not elevated; SCM and CIM inspection are denied. C: has about 37.6 GB free; total RAM could not be read.
- The host PostgreSQL installation/service must remain untouched. No unverified downloads are permitted.

## Minimal remediation

1. Improve Redis test evidence with a correlated consumed stream ID and subsequent authenticated claim assertion. Add runtime cases only when a supported disposable Redis service exists.
2. Extend the effect fixture to force a provider commit followed by lost acknowledgment and separately test unsafe ambiguous behavior and provider-idempotent replay. Do not change coordinator retry safety.
3. Make polling-only, Redis-enabled, and Redis-outage benchmarks comparable; record Redis connections and stream growth only when measured.
4. Execute live Redis/PostgreSQL/pgvector tests and 1,000 completed workflows only when compliant isolated infrastructure is available. Never replace these with mocks or report submitted workflows as completed.
5. Update documentation and roadmap status only from verified evidence; M6 remains open if infrastructure or required results are unavailable.

## Workstream ownership

| Workstream | Owner | Files | Boundary |
|---|---|---|---|
| Infrastructure discovery | `m61_infra` | Read-only | Primary controls service startup/cleanup; no host changes or downloads. |
| Redis correctness | `m61_redis` | `crates/agentrix-coordinator/src/redis_wake.rs`, `crates/agentrix-worker/src/redis_wake.rs`, Redis tests | Do not start shared services; no unrelated production behavior changes. |
| Load benchmark | `m61_load` | `benchmarks/distributed/run_stress.py`, load tests/artifacts | No live run until primary provisions infrastructure. |
| Effect idempotency | `m61_effects` | Provider/effect harness and effect tests | Keep separate from Python-worker load; no live DB test until provisioned. |
| Security/architecture review | `m61_arch_security` | Read-only | Report evidence and boundaries; no edits. |
| Acceptance/CI review | `m61_acceptance_ci` (read-only) | `.github/workflows/ci.yml`, M6 acceptance docs | Primary owns shared documentation and milestone status. |

## Test and security strategy

- Offline: Rust formatting/unit tests and Python unit tests for URL, classifier, and provider-audit logic.
- Live when infrastructure is available: PostgreSQL/pgvector, real Redis, independent processes, Redis outage/restart, claim/fencing checks, 1,000 completed workflows, and provider-side commit audit.
- Keep Redis payloads non-authoritative; worker authentication, PostgreSQL state, and fencing remain the only authority.
- Treat Redis write access as trusted local access. Do not claim `COUNT` bounds bytes or protects against arbitrary local writers.
- Use isolated credentials and databases/Redis keys, bounded startup/run time, sanitized logs, and unconditional cleanup.

## Acceptance gates

- **M6 technical acceptance:** blocked until live Redis consumption/failure tests, 1,000 completed workflows, comparable measurements, recovery and effect-idempotency evidence, and regressions pass.
- **Release security:** remains blocked by unresolved Chroma advisories unless independently verified as fixed.
- **Hosted CI:** unverified without an actual hosted run.
- **Production readiness:** separate assessment, not inferred from local M6 evidence.

## Open blocker

The current environment lacks a supported disposable Redis runtime and pgvector-enabled PostgreSQL. Stop infrastructure-dependent acceptance work until one is provided; do not install or modify the host PostgreSQL service.

## Execution outcome

Offline changes added correlated Redis-consumption/claim debug evidence, stale
hint assertions, bounded Redis benchmark sampling, and a provider commit/drop-
ack fixture for a safe idempotent retry cohort. The Redis process test compiles,
but live Redis and durable PostgreSQL behavior remain unverified. The full
acceptance result is blocked; see `docs/M6_DISTRIBUTED_ACCEPTANCE.md` for exact
commands, counts, environment findings, and limitations.
