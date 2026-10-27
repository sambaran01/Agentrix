# Agentrix Real AI Capabilities and Developer Experience Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `subagent-driven-development` to execute this plan task by task. Steps use checkbox syntax. Do not commit or push.

**Goal:** Extend the existing local-first Agentrix platform with verified real model and embedding providers, reproducible semantic RAG and model evaluations, controllable failure simulation, and an evidence-driven developer console.

**Architecture:** Keep the Python SDK authoritative for provider calls, embeddings, local simulation, evaluation, recording, and replay. Preserve the Rust coordinator and PostgreSQL as the authority for durable workflows and existing evidence APIs. Add only a bounded loopback Python studio API where the browser needs to trigger SDK operations; store evaluation/simulation results as versioned local artifacts unless a concrete requirement proves a coordinator migration necessary.

**Tech Stack:** Existing Python 3.12+, uv, Pydantic v2, Typer, pytest, Ruff and mypy; existing React/TypeScript/Vite/TanStack Query/Vitest console; current Rust/Axum/SQLx/PostgreSQL control plane. New provider or studio dependencies remain optional extras.

**Spec:** User-provided `C:\Users\Lenovo\.codex\attachments\adc53d4b-c94f-4717-90fd-b52f7740aa90\goal-objective.md`.

## Global Constraints

- Preserve PostgreSQL authoritative execution state, Rust coordinator/worker protocols, authentication, leases, fencing, idempotency, and external-effect reconciliation.
- M7 policy and approval implementation, code, migrations, semantics, and acceptance are out of scope; preserve them.
- Keep model/provider calls, local simulation, RAG, evaluation, recording, and replay in Python; do not make them prerequisites for deterministic tests.
- Strict replay fails closed on unavailable captures and never consults live services.
- Bind local APIs to loopback; accept only bounded versioned data and trusted installed handlers; never execute scenario-provided Python or shell.
- Keep provider credentials out of browser bundles, telemetry, reports, and recordings. Never expose credentials through a provider-proxy endpoint.
- Do not infer token counts, cost, provider metadata, execution times, or dashboard metrics. Use explicit unavailable states where evidence is absent.
- Do not download local models, make paid API calls, deploy, commit, or push without explicit authorization.
- Keep Chroma optional and disabled by default while advisories remain unresolved; prefer a Chroma-free path for live RAG acceptance.
- Preserve current public SDK and serialized recording contracts, or introduce and document an explicit compatible version.
- Do not claim public-v1 readiness, universal jailbreak/PII protection, arbitrary-agent observability, or exactly-once external effects.

## Audit Baseline (2026-10-27)

- M1–M6 have local acceptance evidence in the repository; M7 remains in progress. Hosted CI is unverified and Chroma release security remains blocked in the checked-in evidence.
- The SDK already has an async `ModelProvider`, deterministic fake, lazy optional OpenAI Chat Completions adapter, typed errors, optional usage/request IDs, configurable timeout/retries, managed fault handling, recording/replay, and measured boundary duration.
- Ollama and real embedding adapters are absent. The embedding contract is synchronous and deterministic-only. Vector adapters seed some backends, but there is no reproducible chunk/index/corpus-manifest pipeline; pgvector is intentionally query-only.
- RAG has deterministic ranking metrics and literal/citation fixture checks, but no semantic judge contract, dataset aggregation, or end-to-end evaluation runner.
- The console already has evidence-driven Overview, workflow/attempt/timeline/trace inspection, replay-artifact import, evaluation-span inspection, worker views, and system status. It has no provider registry, evaluation-run API, or simulator API. “Simulation Lab” currently links to durable workflow authoring; the Traces link changes the URL/sidebar but the workflow page ignores `tab=traces`.
- Existing untracked user plans include an M4.5.2 plan and M5.3/M6 work. Do not overwrite or edit those files. This plan is stored at a distinct path.

## Architecture Rulings for Review

1. Add an optional, loopback-only Python studio API for bounded scenario/simulation/evaluation operations. Python remains the executor; React never runs arbitrary code and never receives provider secrets. This is the smallest path found that lets the Simulation Lab invoke real SDK APIs because the coordinator exposes no scenario/simulation routes. **Cost if wrong:** one additional local process and API contract to package and maintain.
2. Keep evaluation and simulation artifacts local and versioned initially; continue to use PostgreSQL only for durable workflow state and its existing diagnostics. **Cost if wrong:** cross-run browser views require a local artifact-serving endpoint and will not be available from the coordinator alone.
3. Preserve the synchronous `EmbeddingProvider` contract initially because existing vector adapters call it inside bounded worker threads. Add provider-side timeouts and explicit dimension/model/corpus profile validation; change to async only if measurements demonstrate a need. **Cost if wrong:** async embedding calls occupy a worker thread while waiting, though the configured provider timeout bounds that wait.
4. Keep the existing OpenAI chat abstraction and strengthen it; do not migrate to a different OpenAI API solely for novelty. The current adapter is already tested and managed/replayable. Add streaming only after the shared capture/replay contract has a tested streaming representation; expose capability as unsupported until then.
5. Start live semantic RAG verification with Qdrant local mode. Keep pgvector read-only unless an explicit, separately reviewed indexing contract is added. Do not install or run Chroma while the locked dependency is affected.

## Dependency Graph

```text
Provider contract hardening + Ollama chat
                 │
                 ├── Real OpenAI/Ollama embedding adapters
                 │             │
                 │             └── Chunking + corpus manifest + Qdrant indexing/retrieval
                 │                              │
                 ├── Dataset evaluation + optional judge ── Model comparison artifacts
                 │                              │
                 └── Loopback Python studio API ── Simulation Lab UI
                                                   ├── evaluation/provider pages
                                                   └── debugger/replay/trace integration
```

## Parallel Workstreams and File Ownership

| Workstream | Tasks | Primary ownership | Dependency / concurrency rule |
|---|---|---|---|
| Providers | 1–3 | `managed/providers.py`, new `managed/ollama.py`, provider errors/tests, optional-provider docs | Freeze the shared capability/error contract before other implementation agents depend on it. Do not edit `uv.lock` concurrently. |
| Embeddings and semantic RAG | 4–6 | `rag/**`, new `integrations/openai_embeddings.py`, `integrations/ollama_embeddings.py`, vector-store adapters and focused tests | Starts after Task 1 contract review; Task 4 must finish before indexing and judge work. |
| Evaluation and comparison | 7 | `evaluation/**`, versioned comparison artifacts and tests | Starts after Task 6 settles metric/provenance types; owns comparison artifacts, not RAG metric internals. |
| Simulation and faults | 8 | scenario contracts, `managed/session.py`, simulator fault paths and tests | Can proceed after provider outcome/capability types are stable; avoid simultaneous edits to `managed/session.py`. |
| Studio API | 9 | new `studio/**`, CLI wiring, optional server extra, API tests/docs | Starts after Task 8 schemas are stable; API contract is reviewed before UI work. |
| Simulation UI and debugger | 10–11 | `features/simulation/**`, `features/workflows/**`, `features/traces/**` | Simulation UI starts after Task 9 API contract; debugger can run in parallel after the trace URL/API contract is frozen. |
| Evaluation, replay and provider UI | 12–15 | `features/evaluations/**`, `features/replays/**`, provider feature, overview | Feature modules can be split after API types are fixed; only one owner edits app-shell navigation at a time. |
| Independent acceptance/security review | 16 | Read-only until a finding is assigned; acceptance report and docs integrated by primary | Reviews completed slices without editing implementation files; real-provider requests remain separately gated. |

The objective names eight specialties; use focused implementers for providers,
embeddings/RAG, evaluation/comparison, simulation/faults, Overview/navigation,
Simulation Lab/debugger, evaluation/replay UI, and independent security/testing.
Parallelize only after the shared contract for each dependency is fixed. The
primary agent owns shared API contracts, lockfile sequencing, migrations (if
ever justified), integration, documentation, and milestone status.

## Review Focus

- **Provider retries and outages:** injected clients, 429/5xx, connection refusal, timeout, cancellation, and retry exhaustion must yield bounded typed errors with no fabricated response or leaked exception details. Cover in Tasks 1–2.
- **Malformed/partial provider responses:** empty choices, missing fields, invalid tool JSON, wrong embedding batch length, non-finite vectors, and dimension mismatch must fail closed. Cover in Tasks 1–3.
- **Embedding/corpus incompatibility:** a query using a different model/profile or dimension must not silently rank an existing collection. Cover in Tasks 3–4.
- **Untrusted data and credentials:** prompt/document values, scenario input, local endpoint configuration, artifacts, and provider errors must be bounded and rendered safely; browser responses must never contain credentials. Cover in Tasks 1, 3, 6, and 9.
- **Evidence integrity:** simulated failures, observed live failures, imported artifacts, replay execution, and persisted durable traces must remain distinct; absent measurements stay unavailable. Cover in Tasks 5–9.

---

## Phase 1 — Real Inference

### Task 1: Harden the existing provider contract and OpenAI adapter

**Files:** Modify `packages/python-sdk/src/agentrix/managed/providers.py`, `managed/models.py` only if additive metadata is backward compatible, `managed/errors.py`, `tests/test_managed_contracts.py`, and relevant API/security docs.

**Acceptance:**
- OpenAI retains environment-based auth, configurable timeout and bounded retries; retry behavior remains enforced for injected clients.
- Empty/malformed responses fail as typed errors; observed model ID and request ID are retained only when the provider returns them.
- Provider aliases, requested model, latency and usage are labeled with clear provenance; absent values remain absent.
- Cancellation propagates; credentials and raw provider exception text are absent from diagnostics and errors.
- Existing recording/replay fixtures and strict replay behavior remain compatible.

**Verification:** Focused OpenAI transport mocks, invalid/error/cancellation cases, recording/replay regression tests, then repository Python quality commands. Do not run live calls.

### Task 2: Add an optional Ollama chat adapter

**Files:** Create `packages/python-sdk/src/agentrix/managed/ollama.py`; modify `managed/providers.py`, `managed/errors.py`, `managed/__init__.py`, `packages/python-sdk/pyproject.toml`, `uv.lock`, top-level SDK exports, and add `tests/test_ollama_provider.py`.

**Acceptance:**
- Implement async generation against the documented `/api/chat` endpoint with explicit `stream: false`, configurable loopback endpoint/model/timeout and bounded retries.
- Map only observed usage counts, returned model identity, and request metadata; do not invent values.
- Handle health/model-list check, model-not-installed, connection failure, malformed response, cancellation, timeout and retry exhaustion with sanitized typed outcomes.
- Add explicit `ProviderCapabilities`; current managed `generate` reports streaming unsupported until chunk capture/replay semantics exist.
- The optional extra is not required for core SDK imports; setup docs state Ollama and the chosen model must already be installed and are never downloaded by Agentrix.

**Verification:** Mocked HTTP transport contract tests, provider-free core import, and strict record/replay proving Ollama is not contacted during replay.

### Task 3: Add opt-in OpenAI live integration evidence

**Files:** Create `tests/live/test_openai_live.py`, pytest marker/configuration, and `docs/OPENAI_LIVE_TESTING.md`.

**Acceptance:**
- Ordinary tests never make network requests.
- Live tests require an explicit environment opt-in, an environment credential, a configured model, and hard per-run call/output-token limits.
- Evidence distinguishes mocked, live-success, and blocked/unavailable. Missing credentials or explicit opt-in records BLOCKED; it never reports a mock as live success.
- No key values are printed, and prompts are fixed, non-sensitive, and minimal.

**Verification:** Verify the default suite excludes live tests and the opt-in guard fails closed without credentials. Actual authenticated requests remain blocked until separately authorized; do not count them as passed.

---

## Phase 2 — Semantic RAG

### Task 4: Add real embedding providers and index-profile validation

**Files:** Extend `packages/python-sdk/src/agentrix/rag/embeddings.py`; create `integrations/openai_embeddings.py` and `integrations/ollama_embeddings.py`; modify `integrations/vectordb/base.py`, Qdrant/Chroma/pgvector contracts, optional extras and `uv.lock`; add provider/dimension tests.

**Acceptance:**
- OpenAI and Ollama embeddings implement batch generation, explicit model identity, dimension validation, timeout/error classification, and bounded inputs; deterministic fixtures remain core and explicitly non-semantic.
- Response vector count/order, finite numeric values, model identity, and dimensions are validated. A configured provider choice is required before sending document text to a real provider.
- Collection/index metadata records an embedding profile and rejects incompatible query/index profiles, including same-dimension different-model cases.
- Use separate `openai`/`ollama` and vector-store extras; no provider or vector database becomes a core dependency.

### Task 5: Build explicit document ingestion and a reproducible Qdrant RAG example

**Files:** Add `packages/python-sdk/src/agentrix/rag/chunking.py`, `rag/corpus.py`, and `rag/indexing.py`, plus `examples/` and `scenarios/` acceptance fixtures; modify Qdrant adapter and relevant docs/tests. Do not change pgvector from read-only without a separately documented contract.

**Acceptance:**
- Ingestion has configurable bounded chunk size/overlap, stable document/chunk IDs, deterministic ordering, metadata/source spans, corpus version, embedding model/profile, and explicit indexing result.
- Indexing and query-time retrieval are separate explicit operations; constructors and replay setup do not trigger real embedding calls.
- End-to-end pipeline is documents → chunks → embeddings → Qdrant local store → managed retrieval → model answer → evaluation, with source provenance and per-stage measured latency.
- Qdrant local mode is tested with deterministic embeddings in normal CI and with real embeddings only in an opt-in integration path.
- Chroma remains optional and is not used for initial live acceptance while affected versions remain unresolved.

### Task 6: Complete deterministic RAG metrics and add optional judge evidence

**Files:** Extend `rag/evaluation.py`, `rag/reports.py`, dataset contracts and tests; add a versioned judge rubric/prompt contract only for model-judged metrics.

**Acceptance:**
- Dataset aggregation reports Recall@k, Precision@k, MRR, nDCG, hit rate, retrieval latency and citation validity with sample counts, unavailable behavior and dataset/corpus version.
- Deterministic literal/citation checks retain their existing labels and are never called semantic groundedness.
- Optional relevance/groundedness judge results record provider, model, rubric, prompt version, dataset/corpus version, parse errors, and returned token usage/cost only when evidenced; raw responses are omitted unless safe and explicitly configured.
- Reports distinguish deterministic metrics from judge scores and state that model judgments are not objective ground truth.
- Fix the existing contradiction-evidence classification so a forbidden literal alone is not reported as an observed contradictory fact.

---

## Phase 3 — Model Comparison

### Task 7: Add dataset-based multi-model comparison engine and artifacts

**Files:** Add focused `evaluation/datasets.py`, `evaluation/comparison.py`, and versioned model-comparison artifact models/readers/writers under existing Python artifact conventions; add deterministic tests and docs.

**Acceptance:**
- The same dataset and fixed configuration run across registered providers/models with configurable bounded trials and reproducible seeds where supported.
- Record per-example outcomes and aggregate task/assertion pass rate, structured output validity, tool-call correctness, RAG metrics, failures, latency p50/p95/p99, and usage only when providers return it.
- Cost is estimated only from explicit versioned pricing; otherwise unavailable. Small sample uncertainty is clearly labeled; a single response never establishes model superiority.
- Artifacts are versioned, bounded, secret-safe and exportable; strict source provenance and dataset/model/config identity are included.
- Add normal, invalid dataset/config, provider failure, partial result, cancellation and artifact tamper tests.

---

## Phase 4 — Simulation Lab and Local Studio API

### Task 8: Complete missing controlled fault cases

**Files:** Extend scenario/model fault families and `managed/session.py`/simulation handlers only where missing; add scenario, runner and recording/replay tests.

**Acceptance:**
- Cover invalid tool call, context overflow, partial provider response, retry exhaustion, provider unavailable, malformed structured output, missing citation and retrieval/index failure boundaries.
- Every simulated fault is labeled as injected and is distinguishable from an observed provider failure.
- Existing invocation/attempt/effect/response/ack semantics, `timeout_after_commit`, deterministic seeds, and strict replay remain unchanged.
- Fault tests assert no fabricated provider data and no unrecorded live fallback.

### Task 9: Add a bounded loopback Python studio API

**Files:** Add an optional `studio` extra (`fastapi>=0.115,<1`, `httpx>=0.28,<1`, `uvicorn>=0.30,<1`), focused `agentrix/studio/` service/contract modules, `agentrix studio` CLI entry points, API tests, and local setup/security docs. Recheck supported versions and lock resolution when implementation starts.

**Acceptance:**
- Bind only to loopback by default; reject unsafe bind targets unless a separately reviewed authenticated transport exists. Apply request/body bounds, concurrency limits, timeouts, cancellation, origin checks for browser mutations, and sanitized errors.
- Expose only typed operations for listing/validating registered scenarios and agents, executing supported simulations, and reading/writing bounded versioned results. No paths, Python source, shell, arbitrary import, or remote code are accepted from browser input.
- Provider configuration stays server-side; responses expose only safe adapter/model/capability/health metadata and secret-presence booleans.
- Evaluation/model-comparison operations reuse Python SDK APIs and local artifact storage; execution data is not duplicated into Rust/PostgreSQL.
- Verify restart, cancellation, concurrent request bounds, malformed payloads, disallowed origins, traversal attempts, and no credential leakage.

### Task 10: Build the interactive Simulation Lab

**Files:** Add `web/src/features/simulation/` route/components/API types; update `web/src/app/route-modules.ts`, `console-app.tsx`, the studio API client and Vite loopback proxy; add frontend tests.

**Acceptance:**
- Select a real registered scenario, view its validated graph, configure supported fault/seed controls, execute through the Python studio API, compare baseline/fault-injected outcomes, inspect assertion evidence and save reproducible regression scenarios.
- Results come from actual simulator artifacts/API responses. Unsupported controls are unavailable, not decorative or synthetic.
- Include loading, error, empty, invalid-input and cancellation states; keyboard-accessible controls and responsive layout.
- Existing durable workflow authoring remains under Workflows and no longer masquerades as Simulation Lab.

---

## Phase 5 — Debugging, Traces, Replay and Regression

### Task 11: Fix Traces navigation and compose the execution debugger

**Files:** Update `web/src/app/console-app.tsx`, workflow/trace route modules and page components, typed URL state, and route/browser tests; use existing coordinator APIs unless a specific evidence gap is proven.

**Acceptance:**
- Traces navigation opens a real trace inspection/list surface and selected workflow deep-links to `/workflows/:id?tab=trace`; selected step/attempt survives navigation.
- Compose DAG, persisted attempt timeline and selected-step inspector into three panels with resize/keyboard interaction, search/filter and failed-step emphasis.
- Preserve actual timestamp provenance and unavailable/partial evidence states; do not infer execution start/end or expose raw inputs/outputs without existing redaction permission.
- Route-content tests prove that clicking Traces changes page content, not only sidebar styling.

### Task 12: Complete replay/regression comparison evidence

**Files:** Extend `web/src/features/replays/`, local artifact models and relevant Python regression outputs only where necessary.

**Acceptance:**
- Show original versus replay assertion/output/tool/model differences, timing where measured, recording provenance, missing boundaries and regression trends.
- Clearly distinguish imported artifact inspection from actually executing strict replay; no frontend action implies execution unless a safe explicit SDK operation is wired.
- Keep imported artifacts bounded, validated, memory-only where current contract requires, and rendered as text.

---

## Phase 6 — Evaluations, Overview and Provider UX

### Task 13: Add evaluation workbench and model comparison UI

**Files:** Extend `web/src/features/evaluations/`, add comparison routes/components and typed local studio API clients, and add component/integration tests.

**Acceptance:**
- Dataset/model/provider/config selection runs actual evaluations; views include metrics, comparison chart, retrieval quality, quality-versus-latency, distributions, failed cases, per-example evidence and export.
- Every result displays evaluator/provider/model/dataset/corpus provenance, sample count, metric type and availability. No metric is filled from fixtures outside tests.
- Use bounded pagination and no unbounded polling; accessible table alternatives exist for charts.

**Execution status:** Implemented and verified through UI/API/component tests. Live model comparison is explicitly blocked because no provider models are configured and the live-call gate is disabled; see `docs/AI_CAPABILITIES_ACCEPTANCE.md`.

### Task 14: Add Models & Providers page and targeted Overview improvements

**Files:** Add provider feature route/components; extend Overview only for metrics backed by persisted measurements; update theme/navigation tests.

**Acceptance:**
- Page lists available adapters, configured model names, supported capabilities, embedding dimensions, optional user-triggered health/live test, and observed usage metadata.
- API keys never enter HTML/JS bundles, browser storage, URLs, error text, or logs. Live test actions are explicit and obey opt-in/call limits.
- Overview uses real data sources/windows and explicit unavailable states. Worker utilization remains unavailable until durable samples exist.
- Preserve accessible dark graphite/teal-mint/amber/coral visual hierarchy and existing behavior.

**Execution status:** Implemented and browser-verified. Provider metadata is safe and truthful; no live credentials/models are configured. See the acceptance report for the Ollama health result and live-call limits.

### Task 15: Finish developer usability

**Files:** Extend app shell and feature modules with command palette, search, keyboard navigation, saved filters, deep links, contextual rerun, import/export, empty/loading/error states and accessibility alternatives.

**Acceptance:**
- All actions invoke actual supported behavior; unavailable capabilities are clearly labeled.
- Search, keyboard use, URL state, responsive/reduced-motion, loading/error, and hostile text rendering have browser/component coverage.

**Execution status:** Implemented; Ctrl+K search/navigation and bounded workflow filter behavior are covered by component tests and local browser acceptance. See the acceptance report.

---

## Phase 7 — Acceptance and Release Evidence

### Task 16: End-to-end verification, security review, documentation and capability matrix

**Files:** Update README, API/architecture/security/testing/evaluation docs, provider setup guides, and add a versioned AI-expansion acceptance report. Update ROADMAP only for verified approved work; do not change M7 status.

**Acceptance:**
- Python: `uv sync --all-packages`, Ruff check/format, mypy, pytest and CLI smoke. Rust changes: fmt, clippy, test and build workspace commands. Frontend: npm typecheck, lint, Vitest and build. Run focused real-process/browser acceptance for new boundaries.
- Live OpenAI requests are run only after explicit approval; absent approval/credentials are reported blocked, not passed. Ollama live evidence is reported only if an installed local service/model is observed and used.
- Verify Qdrant live embedding pipeline, offline strict replay, deterministic fault matrix, multi-model comparison with repeated trials, and browser debugging/evaluation/provider flows.
- Re-audit all provider/vector dependencies and current advisories. Chroma use remains disabled unless a fixed version is independently verified; report advisory status separately from technical acceptance.
- Report exact changed files, SDK APIs, pages, mock/live evidence, RAG metrics and limits, comparison evidence, executed checks, security findings, performance observations, blockers, deferred work, and a verified capability matrix.
- No public-v1, hosted-CI, deployment, or production-readiness claim without its own evidence.

**Execution status:** Acceptance and security evidence recorded in `docs/AI_CAPABILITIES_ACCEPTANCE.md`. Deterministic checks and local Simulation/RAG browser flows passed. Live provider credentials/models, optional packages blocked by package-index DNS, and coordinator-dependent traces remain explicitly blocked; no paid calls/downloads were made. M7 remains unchanged.

## Known External Evidence and Sources

- Ollama chat uses `POST /api/chat`; non-streaming responses include completion status and optionally observed prompt/eval token counts. Set `stream: false` for the current one-shot managed contract: https://docs.ollama.com/api/chat
- Ollama embeddings use `POST /api/embed`, accept text or a batch of texts, and return model identity plus vectors: https://docs.ollama.com/api/embed
- OpenAI's official Python SDK documents `AsyncOpenAI`, configurable timeouts/retries, and request IDs on failed status responses: https://github.com/openai/openai-python
- OpenAI embedding requests accept batched inputs and optional `dimensions` for supported model families; returned model, vectors and usage are provider evidence: https://platform.openai.com/docs/api-reference/embeddings/create
- FastAPI supports async path operations with typed Pydantic bodies and an HTTPX-backed `TestClient`; run Uvicorn explicitly on `127.0.0.1`, overriding its all-interface example default: https://fastapi.tiangolo.com/tutorial/first-steps/, https://fastapi.tiangolo.com/tutorial/body/, https://fastapi.tiangolo.com/tutorial/testing/, https://fastapi.tiangolo.com/deployment/manually/
- Current OSV entries report the checked-in Chroma 1.5.9 dependency within affected ranges for CVE-2026-45829, CVE-2026-45830, CVE-2026-45833 and CVE-2026-45831; recheck before any dependency or release decision: https://osv.dev/vulnerability/PYSEC-2026-311, https://osv.dev/vulnerability/PYSEC-2026-3813, https://osv.dev/vulnerability/PYSEC-2026-3814, https://osv.dev/vulnerability/PYSEC-2026-3815
