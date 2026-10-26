# M6 — Distributed workers and benchmarking

Status: implementation in progress; local technical acceptance is not met. `ROADMAP.md` defines M6 as one milestone; there is no M5.3 or M6.1 scope.

## Authoritative requirements

`ROADMAP.md` requires Rust distributed coordination using Redis Streams with PostgreSQL truth, horizontal worker claims, duplicate delivery tests, backpressure, a load generator, a 1,000-workflow fault/restart experiment, baseline comparisons, and CI gates. Exit evidence is a reproducible report of completion, throughput, recovery, p95/p99, peak resources, and duplicate committed effects for supported idempotent tools, including failures and limitations. `docs/BENCHMARKS.md` adds deterministic fixtures and fault schedules, warmups, repeats, raw artifacts, provider-side effect counting, and comparable baselines.

## Reuse and gaps

- Reuse PostgreSQL transactional claims, attempt fencing, registration generations, idempotent result submission, and the versioned HTTP worker protocol. Existing Rust and Python workers already operate as independent processes and claim horizontally through the coordinator.
- Reuse `benchmarks/distributed/run_stress.py` and its deterministic workloads, isolated PostgreSQL setup, configurable workers, latency distributions, and process sampling.
- Missing: Redis coordination, stream duplicate/loss/outage tests, Redis backpressure evidence, a measured 1,000-workflow restart/fault run, provider-side effect audit, true peak resource sampling, comparable M6 baselines, and Redis CI coverage. Existing queue-wait, token, and cost measurements are unavailable unless supported by new unambiguous evidence.
- No M6 frontend feature is specified. Python SDK work is limited to protocol compatibility and worker regression unless the chosen coordination design requires more.

## Architecture boundaries and decisions

- PostgreSQL alone authorizes claims and transitions. Redis messages are bounded wake-up/delivery hints and may be duplicated, delayed, forged, or lost. The existing PostgreSQL polling path must preserve liveness during Redis failure.
- Keep the worker HTTP/JSON protocol and remote pure-handler restriction. Do not disguise effectful Python handlers as pure or claim exactly-once invocation.
- Define the hint producer, consumer, stream/group, acknowledgment, retention, reconnect, and fallback behavior before implementing Redis. Bound memory, pending entries, batch size, waits, and retries. Credentials remain server-side; no browser Redis access.
- **Owner decision (2026-10-25):** Use a separate supported local Rust idempotent-effect cohort with a provider-side audit alongside the 1,000-workflow Python-worker load. Report unsafe effects as ambiguous. Keep remote Python handlers pure; do not present the two cohorts as one workflow or claim exactly-once handler invocation.
- The repeat count and CI-sized smoke load are engineering parameters to record in the report. Unsupported metrics remain unavailable rather than inferred.

## Workstreams and ownership

| Workstream | Scope | Likely files |
|---|---|---|
| Architecture review | Redis non-authority design, failure semantics, effect cohort review | `docs/DECISIONS.md`, design review only |
| Rust backend | Bounded Redis hints and PostgreSQL reconciliation, tests | `crates/agentrix-coordinator/`, `crates/agentrix-worker/`, Cargo manifests/lock |
| Python SDK | Protocol compatibility and real Python worker regression; no invented feature | `packages/python-sdk/` tests |
| Security | Negative hint/credential/secret tests | isolated Rust/process tests, `docs/SECURITY.md` |
| Acceptance | Extend existing distributed harness, baselines, CI smoke gate | `benchmarks/distributed/`, `.github/workflows/ci.yml` |
| Primary integration | Shared files, documentation, full regression, independent gate decisions | `ROADMAP.md`, `docs/BENCHMARKS.md`, acceptance report |

Subagents actually launched:

- `m6_architecture`: read-only roadmap/architecture audit; identified unresolved Redis failure and backpressure decisions.
- `m6_backend`: partial Rust inventory; stopped at an agent usage limit before implementation.
- `m6_frontend_sdk`: confirmed M6 has no frontend feature and no required Python SDK redesign.
- `m6_acceptance`: found that the earlier harness did not establish the 1,000-workflow or provider-audit exit evidence.
- `m6_redis`: implemented the optional bounded Redis wake-hint path and reviewed its failure semantics. The review found and the primary fixed healthy `XREAD BLOCK` nil handling; live Redis behavior is still unverified.
- `m6_benchmark`: implemented the distributed harness extensions and separate provider-audited effect cohort; review narrowed effect claims and led to explicit Redis configuration/preflight in the load harness.
- `m6_security_tests`: added ignored real-process Redis hint security tests and reviewed the authorization boundary. The duplicate/forged-hint test remains unrun without Redis.

The primary agent owns shared documentation, regression integration, and the acceptance verdict. No subagent marked M6 accepted.

## Requirements-to-tests matrix

| Requirement | Focused verification | Real-process or CI evidence |
|---|---|---|
| Redis hint, PostgreSQL truth | duplicate/delayed/lost/forged hint and stale fence negative tests | coordinator and workers against disposable PostgreSQL/Redis; Redis outage/recovery |
| Horizontal claims | multi-worker ownership and registration-generation assertions | independent Rust/Python processes, per-worker claims and results |
| Backpressure | configured bound tests for stream, batch, wait, reconnect and overload | measured backlog, recovery, PostgreSQL connection pressure |
| Duplicate delivery | one accepted completion and no state resurrection; handler invocation counted separately | deliberate stream redelivery and lost acknowledgment |
| 1,000-workflow fault/restart | deterministic seed and fault schedule; bounded completion and recovery | raw 1,000-workflow run with worker failure and coordinator restart |
| Baselines | identical fixtures and sample environment | sequential, coordinator without faults, faulted with/without idempotency where safe |
| Exit metrics | p95/p99, throughput, completion, recovery, actual peak resources, provider-side committed effects | repeated measured runs, exact commands and raw artifacts; unavailable metrics labeled |
| CI | Redis integration and bounded smoke tests | local workflow validation; hosted run independently verified when available |

## Phases and gates

1. Resolve the supported effect cohort and finalize Redis hint design. Record material choices in `docs/DECISIONS.md`; security-review failure and credential behavior.
2. Add the smallest Redis coordination slice while retaining PostgreSQL polling. Test duplicate/lost hints, outage, fencing, and bounded shutdown before scaling.
3. Extend the existing harness for deterministic faults, 1,000 workflows, baselines, provider-side effect counts, and peak resource sampling. Run with isolated PostgreSQL/pgvector and Redis; retain sanitized artifacts.
4. Add bounded CI gates; run Rust, Python, frontend regression and database-gated process tests. Run dependency audit without exceptions.
5. Publish actual failures, limits, commands, distributions, and four independent verdicts: M6 technical acceptance, release security, hosted CI, and production readiness. Update the roadmap only if its exit evidence passes.

## Security and acceptance constraints

Redis never authorizes work. No remote effectful Python handlers, untrusted code execution, browser credentials, or universal exactly-once claim. Existing Chroma advisories remain a release-security blocker unless a verified remediation and audit establish otherwise. Hosted CI stays unverified without an actual successful hosted run. Do not modify the host PostgreSQL service; use disposable infrastructure. Do not commit or push.

The effect-cohort decision is resolved; implementation and real-process evidence remain outstanding. Do not treat an unmeasured approximation as the roadmap's duplicate committed-effect evidence.
