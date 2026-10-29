# Agentrix roadmap

## RC1 release-candidate hardening — 2026-10-28 [LOCAL BASELINE VERIFIED; RELEASE GATES OPEN]

RC1 adds no provider or UI scope. It fixes coordinator Host/DNS-rebinding and
cross-site mutation boundaries, verifies current-source workflow/approval/browser
and packaging paths, and prepares a bounded generation-groundedness harness.
The final optimized binary dependency closure excludes the affected RSA crate,
but the full lockfile audit remains red. Real local semantic retrieval is
verified; generation is pending an approved installed runtime/model. Source/data
redistribution, reporting-contact and retention decisions remain owner gates.
No stable-v1 approval, hosted CI, publication, commit or push is implied. See
[RC1 acceptance](docs/RC1_RELEASE_ACCEPTANCE.md) and [release gates](docs/RELEASE_GATES.md).

## Release hardening evidence — 2026-10-28

M7's fourteen local approval/policy acceptance scenarios now pass, including real
authenticated browser decision/reload, process restart/fencing and a protected
provider-effect cohort. Real local BGE/ONNX embeddings and pgvector retrieval
were measured twice with identical rankings; generated-answer groundedness is
still pending because no local generation model is installed. Chroma support
was removed; the refreshed Python lock audit is clean. The inactive SQLx MySQL
RSA lockfile advisory remains unresolved and the full Rust audit is red.
Historical milestone descriptions below retain their original run evidence;
the current dispositions are in [release hardening acceptance](docs/RELEASE_HARDENING_ACCEPTANCE.md).
Hosted CI was explicitly excluded, live AWS remains pending, and stable-v1
release readiness is not granted.

## Multi-provider initiative [AUTHORIZED; OFFLINE ACCEPTANCE VERIFIED; LIVE ACCEPTANCE BLOCKED]

This separately scoped initiative extends the existing Python managed-provider
registry with Gemini, Anthropic and OpenRouter, adds Gemini retrieval embeddings,
and connects configured providers to existing Studio/evaluation/comparison paths.
It does not change M7 or the existing M8 definition/status.

- [x] Verify additive contracts, optional extras, credential isolation, provider
  adapters, embedding profiles, simulation faults and strict replay regressions.
- [ ] Verify Models & Providers metadata, conditional capabilities, explicit
  invocation gates and browser behavior without exposing credentials.
- [x] Complete integrated local Python/frontend/package/security verification and
  publish exact mock-versus-live evidence in
  [multi-provider acceptance](docs/MULTI_PROVIDER_ACCEPTANCE.md).
- [ ] Gemini bounded live smoke acceptance after explicit model/budget approval;
  Anthropic/OpenRouter paid calls remain unapproved.

See [architecture](docs/MULTI_PROVIDER_ARCHITECTURE.md),
[configuration](docs/PROVIDER_CONFIGURATION.md), and
[implementation plan](docs/superpowers/plans/2026-10-27-multi-provider-llm-integration.md).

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
**Exit:** Valid/invalid scenario checks; refund happy-path and timeout-after-commit tests; duplicate-effect assertion catches a real duplicate; local lint/type/tests and CLI E2E tests pass. Final audit passed 123 tests, verified clean locked uv synchronization, and ran both demos and report reads from a freshly installed wheel; hosted CI status remains pending.
**Risks:** Framework tool interception, optional cooperative limits, and nondeterminism in developer-provided agents. **Deferred:** LLM replay, Rust durable infrastructure, PostgreSQL, dashboard, remote workers.

## M2 — Recording, replay, regression [COMPLETE LOCALLY; HOSTED CI PENDING]
**Tasks:**
- [x] M2.1 Versioned execution recording and managed-tool capture. Local acceptance checks pass: safe/unsafe CLI runs, ordered interaction/effect evidence, bounded canonical JSON, redaction, atomic persistence, and the full Python quality suite.
- [x] M2.2 Strict recorded interaction replay. Local acceptance checks pass: exact unsafe-refund replay with 2 historical effects and no handler calls; safe-refund replay fails closed on redacted idempotency keys; divergence, typed outcomes, reader safety, Ruff, mypy, and pytest (187 passed).
- [x] M2.3 Strict-replay regression comparison and drift detection. Local acceptance checks pass: exact/divergent interactions, output diff/type/missing-value checks, unavailable assertion/state evidence, CLI status/JSON, Ruff, mypy, and pytest (213 passed).
- [x] M2.4 Optional native LangGraph adapter using Agentrix-managed tools, faults, recording, replay, and regression. Local acceptance checks pass: optional core dependency boundary, state isolation, managed ToolNode calls, safe/unsafe refund demos, recording/replay/regression, Ruff, mypy, and pytest.
- [x] M2.5 LLM provider/retrieval managed boundaries, deterministic offline RAG testing, provider fault injection, recording, strict replay, and regression evidence. Local acceptance checks pass: core-only imports, mocked OpenAI adapter, grounded/insufficient-evidence RAG CLI runs, schema-v2 capture, strict replay, regression MATCH, Ruff, mypy, and pytest (291 passed).
- [x] M2.6 End-to-end integration hardening, acceptance testing, security review, clean packaging/installed CLI verification, and CI readiness. Local checks pass; hosted CI is not verified (GitHub Actions API returned 404 under the available connection).
**Exit:** Offline refund, recording/replay/regression, LangGraph, and RAG acceptance workflows pass; strict replay remains fail-closed; clean core/all-extras wheel installations and installed CLI are verified; package checks, Python quality checks, and documentation links pass; no unresolved P0/P1 defects remain. Hosted CI status is tracked separately.
**Risks:** prompt/document privacy, name-based redaction gaps, trusted plugins and direct network calls outside managed boundaries, provider API drift, and unavailable redacted captures. **Deferred:** durable coordinator.

**Deferred M2 follow-up:** Multi-run baseline management and broader prompt/model/scenario provenance comparison are not implemented by M2.6 and remain future work; this hardening milestone does not imply those capabilities exist.

## M3 — Durable workflow execution [COMPLETE LOCALLY; HOSTED CI PENDING]
**Tasks:**
- [x] M3.1 Rust workspace, typed core identifiers, coordinator configuration, health/version endpoints, tracing, bounded graceful shutdown, and independent Rust CI. Local Rust/Python checks pass; hosted CI is pending and `uv sync` was unavailable in the local shell.
- [x] M3.2 PostgreSQL schema and embedded migrations; transactional workflow/step state transitions and append-only event history; bounded create/read API; persistent readiness and restart verification. Local Rust checks and 14 PostgreSQL integration tests pass against a disposable PostgreSQL 18 cluster; hosted CI is pending.
- [x] M3.3 Sequential in-process Rust step execution, PostgreSQL-backed worker leases/heartbeats/fencing, cancellation, and expired-lease recovery. Local Rust checks pass with a disposable PostgreSQL 18.6 cluster; hosted CI remains pending.
- [x] M3.4 Bounded durable retry policies, attempt history, stable step-operation identities, external-effect reconciliation, and versioned manual resolution. Local PostgreSQL recovery/reconciliation tests pass; hosted CI remains pending.
- [x] M3.5 Optional typed async Python client for Rust `/v1`, persisted step results, retry/effect inspection, cancellation and versioned resolution. Local Python/Rust/PostgreSQL acceptance passes; hosted CI remains pending.
- [x] M3.6 End-to-end reliability audit, process-kill recovery tests, Python/Rust/PostgreSQL acceptance, security review, clean packaging, and local performance baseline. Local acceptance passed; hosted CI is not verified.
**Exit:** A persisted workflow resumes after worker and coordinator restarts; ambiguous external effects are surfaced and reconciled or protected by documented idempotency; the Python SDK submits and inspects supported Rust-handler workflows without claiming Python callable execution. Local M3.6 evidence, residual limitations, and release gates are in [M3 release readiness](docs/M3_RELEASE_READINESS.md).
**Risks:** split-brain claims; crash-after-effect-before-ack. **Deferred:** multi-node scale and UI.

## M4 — Distributed workers, RAG reliability, and observability [M4.1–M4.6 TECHNICALLY ACCEPTED LOCALLY; RELEASE SECURITY BLOCKED; HOSTED CI PENDING]
**Tasks:**
- [x] M4.1 Authenticated worker registration, capability advertisement, heartbeats, registration leases, expiry, and lifecycle inspection. Local Rust/PostgreSQL tests and real two-worker/coordinator process acceptance pass; hosted CI remains pending. No task claiming or remote execution is implemented.
- [x] M4.2 Remote Rust task claiming, capability-aware dispatch, independent worker execution, fenced result submission, durable duplicate-result acknowledgements, and crash/restart recovery. Local PostgreSQL and multi-process acceptance passed; hosted CI remains unverified.
- [x] M4.3 Distributed Python workers for explicitly allowlisted pure handlers, with optional LangGraph/LangChain adapters. Local verification passed: Rust checks (138 passed, 2 ignored), Python suite (339 passed), seven real PostgreSQL/Python process E2E tests, and two Rust worker-process acceptance tests; hosted CI remains pending.
- [x] M4.4 RAG reliability, optional Chroma/Qdrant/pgvector adapters, deterministic retrieval faults, retrieval/answer evaluation, and RAG regressions. Local acceptance passed: real pgvector on disposable PostgreSQL, Chroma/Qdrant local integrations, distributed Python-worker RAG fault matrix, full Rust workspace, and Python suite. Four unresolved Chroma advisories block release without human risk acceptance; hosted CI remains unverified. Evidence: [M4 RAG acceptance](docs/M4_RAG_ACCEPTANCE.md).
- [x] M4.5 Distributed observability, trace/timeline APIs, SDK/CLI inspection, and operational diagnostics. Technical acceptance passed locally: the combined coordinator/Rust/two-Python-worker process matrix, PostgreSQL retention and recovery checks, OTLP failure isolation, and reproducible disabled/local/OTLP benchmark all passed. The locked audit still reports four unresolved Chroma advisories; release-security approval remains blocked and hosted CI is unverified. See [M4 observability acceptance](docs/M4_OBSERVABILITY_ACCEPTANCE.md).
- [x] M4.6 Distributed reliability and release hardening — **technical acceptance passed locally**. M4.6.1 passed eight real-process fault injections, six PostgreSQL pool/query/transaction tests, bounded Python OTLP-outage shutdown, secret-label redaction regression, full local Rust/Python regression, and controlled worker/concurrency profiles. Reproduced and fixed Python heartbeat sequence advancement before acknowledgment and fatal-heartbeat clean-exit handling; final combined-process liveness campaigns passed 30 standard, 10 below-normal-priority, and 10 injected-delay runs. Historical pre-fix failures remain documented. The Chroma audit remains a separate release-security blocker; hosted CI is unverified and production readiness is not assessed. Evidence: [M4.6 distributed reliability acceptance](docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md).
**Exit:** Supported real adapters and offline RAG examples pass; retrieval faults and metrics are deterministic; required evidence is explicit; distributed worker RAG passes against isolated PostgreSQL; optional pgvector integration is verified or explicitly excluded from supported acceptance.
**Risks:** retrieved text is untrusted; score meaning varies by provider; adapter integrations and worker execution do not provide network isolation or semantic truth guarantees; the optional locked Chroma dependency has four unpatched advisory IDs. CI has a narrow visible audit exception, not a clean audit or accepted risk. **Deferred:** policy/approval enforcement previously listed under M4.4–M4.5 is not implemented by the RAG milestone.

## M5 — Developer studio [DEFINED M5.1–M5.2 SCOPE TECHNICALLY ACCEPTED LOCALLY; M5.3 NEVER APPROVED]
**Tasks:**
- [x] M5.1 Local developer control plane: React/TypeScript/Vite workflow explorer, execution timeline, attempts, distributed traces, evidence-based failure explanations, worker inspection, RAG evidence, and coordinator status over bounded Rust APIs. Real PostgreSQL/process/browser acceptance passed locally; hosted CI is unverified. Numeric RAG ranking metrics and host resource metrics remain unavailable where the backend does not persist them. See [M5 control-plane acceptance](docs/M5_CONTROL_PLANE_ACCEPTANCE.md).
- [x] M5.2 Workflow DAG authoring with serial dependency readiness, local M2 replay-artifact comparison, and accurate persisted per-workflow metrics. Real PostgreSQL/process/browser acceptance, Rust/Python/frontend regressions, and independent code review passed locally. Cost estimates remain unavailable because token usage and versioned pricing are not persisted. See [M5.2 studio acceptance](docs/M5_STUDIO_ACCEPTANCE.md). Release security remains blocked by the four Chroma advisories; hosted CI is unverified.
**Defined M5 exit:** M5.1 and M5.2 are the only approved M5 scope and are technically accepted locally. M5.3 was never an approved milestone; no M5.3 requirements or completion are claimed. M5 local technical status does not change the separate release-security, hosted-CI, and production-readiness gates.
**Risks:** sensitive trace data; misleading unsupported metrics. Hosted multi-user access is outside M5.1.

## M6 — Distributed workers and benchmarking [TECHNICALLY ACCEPTED LOCALLY; RELEASE SECURITY BLOCKED; HOSTED CI UNVERIFIED]
**Tasks:** Rust distributed coordination with Redis Streams and PostgreSQL truth; horizontal worker claims; duplicate delivery tests; backpressure; load generator; 1,000-workflow fault/restart experiment; baseline comparisons; CI gates.
**Exit:** Reproducible report of completion, throughput, recovery, p95/p99, peak resources, and duplicate committed effects **for supported idempotent tools**. Publish failures and limitations.
**Risks:** non-idempotent external services; environment-dependent benchmarks.

M6 technical acceptance passed locally on 2026-10-26. Three comparable
1,000-workflow profiles, the combined worker-crash/coordinator-restart/Redis
outage profile, live Redis hint/outage tests, provider-side idempotency evidence,
PostgreSQL fault tests, and Rust/Python regressions passed. Sampled resource
collection errors and unavailable worker recovery latencies are documented.
Release-security approval remains blocked by unresolved Chroma advisories;
hosted CI is unverified and production readiness is not assessed. See
[M6 distributed acceptance](docs/M6_DISTRIBUTED_ACCEPTANCE.md).

See [detailed M1 tasks](docs/M1_IMPLEMENTATION_PLAN.md), [demo acceptance](DEMO.md), and [test strategy](docs/TESTING_STRATEGY.md).

## M7 — Local authorization, policy enforcement, and durable human approval [TECHNICAL ACCEPTANCE PASSED LOCALLY; RELEASE GATES SEPARATE]

**Goal:** Let a developer attach a deterministic versioned policy to a workflow and require authenticated local-operator approval for explicitly sensitive registered operations. The coordinator blocks protected dispatch until PostgreSQL records a valid decision bound to the exact persisted operation. Approval and every decision remain durable and auditable across process restarts.

**Scope:** `ALLOW`, `DENY`, and `REQUIRE_APPROVAL` policy decisions; explicit defaults and exact handler identity matching; local single-operator credential setup/rotation; authenticated bounded coordinator APIs; transactional PostgreSQL request/decision/audit persistence; pre-claim and pre-invocation enforcement with fencing and input/policy fingerprint binding; cancellation, expiry, restart/retry behavior; accessible browser inspection and decision UX; compatible typed Python configuration; real-process and browser acceptance.

**Exclusions:** M5.3 (never approved); hosted identity, multi-user RBAC, tenant isolation, MFA, remote console access, arbitrary policy expressions, OS/network sandboxing, remote effectful Python handlers, automatic retries for ambiguous external effects, universal exactly-once execution, and M8 work.

**Acceptance criteria:** (1) Legacy no-policy workflows retain existing behavior. (2) Invalid/unknown policy fails closed; configured rules deterministically allow, deny, or wait for approval. (3) Unapproved, rejected, expired, stale, changed-input, cancelled, or stale-fence operations never invoke protected handlers. (4) Authenticated operator decisions use an explicitly provisioned credential, reject missing/invalid/forged identities, and are atomic/idempotent under duplicate and conflicting submissions. (5) PostgreSQL preserves request and decision history across coordinator/worker restarts; duplicate decisions do not duplicate provider effects. (6) Approval is revalidated at authoritative dispatch/start boundaries without weakening M6 leases, fencing, idempotency, or ambiguous-effect recovery. (7) Required API, frontend, Python, security-negative, real-process/browser, M6 recovery regression, and full language-specific checks pass with exact counts. (8) `docs/M7_APPROVAL_ACCEPTANCE.md` reports test/process evidence and separately states release security, hosted CI, and production readiness.

**Current evidence:** All fourteen local scenarios passed; see [M7 release acceptance](docs/RELEASE_M7_ACCEPTANCE.md) and the dated addendum in [M7 approval acceptance](docs/M7_APPROVAL_ACCEPTANCE.md). Release-security approval remains separate: Chroma was removed, but the inactive Rust RSA lockfile advisory is unresolved. Hosted CI was excluded from this initiative and remains unverified. Production readiness requires a separate operational/security assessment.

## M8 — Live integration, end-to-end verification, and release hardening [AUTHORIZED; TECHNICAL ACCEPTANCE IN PROGRESS]

**Goal:** Establish reproducible, evidence-backed local acceptance for the existing provider, embedding, semantic RAG, evaluation, comparison, fault/simulation, debugger, replay, provider-management, and frontend capabilities. This is an integration and release-hardening milestone, not a new broad feature expansion.

**Scope:** Fresh audit and bounded plan; safe disposable local infrastructure; real Ollama/OpenAI/embedding/vector acceptance when already available and authorized; mock/contract coverage where live services are unavailable; coordinator/worker/browser integration; full feasible Rust/Python/frontend checks and packaging; targeted bundle investigation; independent security/dependency review; quickstart and exact acceptance report.

**Exclusions:** No AWS deployment, paid OpenAI call without explicit per-test approval, automatic local model downloads, changes to M7 policy/approval semantics, unrelated service/container manipulation, commit, push, hosted-CI success claims without a completed run, Chroma advisory suppression, or public-production-readiness claim.

**Acceptance:** Every requested capability is either verified with reproducible evidence or explicitly classified blocked with the observed reason. Fixtures, mocks, simulated failures, and live measurements remain distinct. Disposable service ownership and shutdown are verified. M7 is unchanged. `docs/M8_LIVE_INTEGRATION_ACCEPTANCE.md` records exact revision/worktree state, topology, commands/results, metrics, security findings, blockers and reproduction steps. Roadmap completion requires that report and all feasible local gates to be verified; external/paid gates remain separate.

**Current gates:** Release hardening reran local Rust/Python/frontend checks,
real coordinator/worker integration, M7 browser acceptance and packaging. It
also measured actual local semantic embeddings and pgvector retrieval twice;
these are distinct from the earlier fixed-vector and in-memory fixtures.
Generation-groundedness and unavailable live providers remain pending; no
live AWS request was authorized. Python audit is now clean after Chroma removal,
but the inactive Rust RSA lockfile audit remains red. Hosted CI is unverified.
M8 is not release-ready. See [current release hardening acceptance](docs/RELEASE_HARDENING_ACCEPTANCE.md),
[M8 implementation and verification plan](docs/superpowers/plans/2026-10-27-m8-live-integration.md)
and the historical [M8 live integration acceptance](docs/M8_LIVE_INTEGRATION_ACCEPTANCE.md).

## M9 — AWS Bedrock provider and integration acceptance [AUTHORIZED; LOCAL-STACK AND MOCK ACCEPTANCE VERIFIED; LIVE AWS PENDING]

**Goal:** Add a capability-aware Bedrock provider through the existing managed
model contracts, with tested Converse/ConverseStream paths, explicit
InvokeModel family adapters, Titan embeddings, Studio metadata, and
recording/replay coverage.

- [x] Implement the optional boto3-backed provider and Titan Text Embeddings V2
  adapter; keep credentials out of recordings and ignore ambient custom
  endpoint URLs for SDK-owned clients.
- [x] Verify deterministic provider, embedding, error, recording/replay, Studio
  contract, and credential-redaction behavior using mocked clients.
- [x] Verify the complete coordinator/worker/database stack and Studio browser
  API against disposable local infrastructure.
- [ ] Run bounded live AWS identity/model acceptance after explicit operator
  authorization; no account identity or model call has been made in this run.

M9 local stack acceptance now includes real coordinator, Rust/Python workers,
PostgreSQL/pgvector, Redis restart/security checks, and persisted browser/debugger
evidence using approved local execution. Optional SDK dependencies are installed.
The milestone remains open for live AWS acceptance: the user explicitly chose to
keep the prepared bounded Bedrock smoke test pending; no AWS call has been made.
See [Bedrock architecture](docs/BEDROCK_ARCHITECTURE.md),
[configuration](docs/BEDROCK_CONFIGURATION.md), and the current
[acceptance report](docs/BEDROCK_ACCEPTANCE.md). M8 remains defined and in
progress above; this separate Bedrock scope does not change M7 semantics.


## M10 Campaign A — Security, correctness and chaos [BOUNDED LOCAL EVIDENCE VERIFIED; EXPLICIT GAPS]

The authorized adversarial campaign added seeded state/concurrency, API,
recording/replay, provider-wire fault and Studio security tests. Fresh local
Python/Rust/frontend, real M7/browser, PG restart and Redis/process fault runs
passed. Windows symlink acceptance is blocked; finite test coverage is not a
security certification. See [Campaign A acceptance](docs/M10_CAMPAIGN_A_ACCEPTANCE.md)
for exact status, failed setup attempts and remaining NOT TESTED cases. The
inactive RSA lockfile advisory and RC1 publication/generation/owner decisions
remain open. No unrelated future M10 campaign is marked complete.

## M10 Campaign B — Performance, concurrency and endurance [BOUNDED LOCAL EVIDENCE VERIFIED; EXPLICIT LIMITS]

The local campaign completed concurrency trials through C100, stopped further
escalation at the configured latency threshold, and passed 10-minute/30-minute
soaks, controlled process/Redis/PostgreSQL recovery, real Studio/browser probes
and final Python/Rust/frontend regression. C50 met the short-run ladder latency
rule; sustained evidence is the separately measured C5 30-minute mix, not a
production capacity promise. Matched worker-slot tuning improved the measured
rate; no product durability, M7, logging, cache or SQL semantics were weakened.
See [Campaign B acceptance](docs/M10_CAMPAIGN_B_ACCEPTANCE.md) for exact counts,
artifact hashes, hardware limits, initial failed runs and untested scenarios.
Existing RC1 security/publication/live-generation gates remain open. No cloud,
hosted CI, commit or push was performed by this campaign.
