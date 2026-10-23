# Agentrix roadmap

**Baseline:** 2026-10-23. Task completion is tracked below; status changes require implementation and verification evidence.

## Sequencing principles
- Each milestone must yield a usable capability, with automated tests and a demonstrable scenario.
- Stabilize schema and effect semantics before runtime complexity.
- Distinguish test harness execution (M1–M2) from durable production-style workflow execution (M3+).
- No fixed timeline: progress is gated by exit criteria.

## M1 — Local agent testing foundation [COMPLETE LOCALLY; HOSTED CI PENDING]
**Goal:** Installable Python package and CLI that runs a Python agent against stateful simulated tools and returns trustworthy assertions.
**Dependencies:** None.
**Tasks:**
- [x] M1.1 uv workspace, installable package, CLI `--help`, CI, ignore generated artifacts. Local checks pass; hosted CI run pending.
- [x] M1.2 Versioned YAML scenario models, strict loader and `validate` command. Local acceptance checks pass: valid and invalid CLI behavior, duplicate/unsafe YAML rejection, Ruff, mypy, and pytest.
- [x] M1.3 Callable/async agent adapter, explicit tool-handle context, and local runner. Local acceptance checks pass: sync/async invocation, structured outputs, timeouts, Ruff, mypy, and pytest.
- [x] M1.4 Stateful simulator with invocation/attempt/commit/response accounting. Local checks pass: isolated state, refund effects, idempotency, async concurrency, Ruff, mypy, and pytest (81 passed); `uv sync` unavailable in the shell.
- [x] M1.5 Deterministic fault injection and registered-tool invocation limits. Local checks pass: fault occurrence/reset, timeout/effect ordering, retries/idempotency, sync/async/concurrent calls, Ruff, format, mypy, CLI smoke checks, and pytest (95 passed); `uv sync` unavailable in the shell.
- [x] M1.6 Deterministic assertions and JSON run reports under `.agentrix/runs/`. Local checks pass: effect-ledger counting, strict final-state comparison, status classification, redaction, bounded atomic report persistence, Ruff, mypy, and pytest (109 passed); `uv` is unavailable in the shell.
- [x] M1.7 End-to-end refund examples, CLI `test`/`report`, nonzero failure exit code, docs, local tests, and Python CI gates. Local checks pass; hosted CI pending.
**Exit:** Valid/invalid scenario checks; refund happy-path and timeout-after-commit tests; duplicate-effect assertion catches a real duplicate; local lint/type/tests and CLI E2E tests pass. `uv sync` is unverified in this environment because `uv` is unavailable; hosted CI status remains pending.
**Risks:** Framework tool interception; ambiguous timeout semantics; non-deterministic reference agent. **Deferred:** LLM replay, Rust durable infrastructure, PostgreSQL, dashboard, remote workers.

## M2 — Recording, replay, regression [NOT STARTED]
**Tasks:** event envelopes and capture hooks; strict model/tool replay with missing-record failure; divergence detection; run comparison; prompt/model/scenario version association; optional LangGraph adapter; regression CLI.
**Exit:** A captured failing run replays with no live calls; changing an agent decision produces a reported divergence; regression suite fails CI on deterministic assertion regression.
**Risks:** incomplete adapter capture; privacy leakage. **Deferred:** durable coordinator.

## M3 — Durable workflow execution [NOT STARTED]
**Tasks:** Rust durable execution engine using stable Rust, Tokio, Axum, SQLx, and PostgreSQL; legal state transitions; transactional task claims/leases with fencing; versioned HTTP/JSON Python worker protocol; checkpoint/retry/cancel/recovery; idempotency-aware action records; restart tests.
**Exit:** A persisted workflow resumes after worker and coordinator restarts; ambiguous external effects are surfaced and reconciled or protected by documented idempotency.
**Risks:** split-brain claims; crash-after-effect-before-ack. **Deferred:** multi-node scale and UI.

## M4 — Permissions, approvals, security [NOT STARTED]
**Tasks:** Rust-backed deny-by-default tool policy; per-tool authorization; approval wait/resume/reject/expire; audit events; budgets; explicit isolation threat model and enforcement.
**Exit:** Unauthorized tool effects blocked in tests; approvals survive restart; denial and expiration tested.
**Risks:** sandbox escape, policy bypass. **Deferred:** broad enterprise IAM.

## M5 — Observability and developer studio [NOT STARTED]
**Tasks:** OpenTelemetry instrumentation; Rust query APIs; React/TypeScript/Vite dashboard; timelines; DAG; event/effect inspection; replay diff; run metrics and cost estimates.
**Exit:** Every UI metric backed by stored run data; failure traced to event/effect; loopback-only default.
**Risks:** sensitive trace data; misleading cost estimates.

## M6 — Distributed workers and benchmarking [NOT STARTED]
**Tasks:** Rust distributed coordination with Redis Streams and PostgreSQL truth; horizontal worker claims; duplicate delivery tests; backpressure; load generator; 1,000-workflow fault/restart experiment; baseline comparisons; CI gates.
**Exit:** Reproducible report of completion, throughput, recovery, p95/p99, peak resources, and duplicate committed effects **for supported idempotent tools**. Publish failures and limitations.
**Risks:** non-idempotent external services; environment-dependent benchmarks.

See [detailed M1 tasks](docs/M1_IMPLEMENTATION_PLAN.md), [demo acceptance](DEMO.md), and [test strategy](docs/TESTING_STRATEGY.md).
