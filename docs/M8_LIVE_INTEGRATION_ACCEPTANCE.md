# M8 Live Integration Acceptance

**Current update — 2026-10-28:** Subsequent release hardening removed Chroma,
completed M7's fourteen local scenarios, verified real BGE/ONNX embeddings with
pgvector twice, and reran packaging and Rust/Python/frontend checks.
Generation-groundedness and live cloud gates remain pending; the inactive Rust
RSA lockfile advisory is unresolved. See
[current release hardening acceptance](RELEASE_HARDENING_ACCEPTANCE.md).

**Historical M8 status:** local verification substantially passed; live semantic-provider and release-security gates remained blocked at this report's original revision. This is not a production-readiness claim.

## Revision and worktree

- Repository: `C:\Users\Lenovo\Desktop\Agentrix`
- Base revision at audit: `7b977b3d55b6dcb71b0734ff857e08877b52f950`
- Final revision remains the same; no commit or push was made.
- Worktree is dirty and contains the ongoing AI-capabilities initiative, M8 harness/report changes, and generated local acceptance artifacts. These changes were preserved; no cleanup/reset was performed.
- M8 was not previously defined in `ROADMAP.md`; it is recorded as a new authorized milestone. M7 policy/approval source, migrations, and semantics were not changed. The only M7-adjacent changed path is a Rust integration-test helper that removes inherited Redis environment from a spawned test coordinator and can capture bounded/redacted stderr when explicitly enabled.

## Scope and phase disposition

The finite M8 plan is [2026-10-27-m8-live-integration.md](superpowers/plans/2026-10-27-m8-live-integration.md). The audit found the initiative features already implemented, so work focused on acceptance, environment recovery, a test isolation fix, an OpenAI endpoint hardening fix, frontend chunk splitting, CI/quickstart, and evidence.

| Phase | Result |
| --- | --- |
| Baseline and contract audit | Completed against the dirty tree and roadmap. |
| Provider and embedding contracts | OpenAI/Ollama mock contracts passed. Live providers blocked by availability/approval gates below. Both OpenAI adapters now pin the official endpoint so ambient `OPENAI_BASE_URL` cannot redirect the key. |
| Vector/RAG and comparison | Fixed-vector pgvector and in-memory Qdrant adapter acceptance passed; semantic/live-provider quality blocked. Deterministic evaluation/comparison tests passed. |
| Fault, simulation, debugger | Fault/recovery and process integration passed. Browser Simulation Lab, remote worker debugger, and replay acceptance completed with fixture-vs-live distinctions. |
| Frontend, CI, packaging, performance | Local tests/typecheck/lint/build and Python packaging/type/lint checks passed. CI was extended but no hosted run was performed. |
| Security and final report | Independent review completed. Chroma remains a release blocker. This report and roadmap status record the evidence and limits. |

## Infrastructure topology

- Disposable PostgreSQL 18 container with pgvector extension 0.8.7, published only to loopback on a unique port and labeled by a unique M8 run ID.
- Separate disposable loopback Redis service for Redis acceptance. M6 outage/restart acceptance used the repository's ownership-correct M6 runner rather than the M8 service owner.
- Rust coordinator configured for the disposable PostgreSQL instance and loopback HTTP.
- A real Rust worker process registered with the coordinator using a fresh worker ID and generated bearer token. The token was not printed or persisted in this report.
- Python worker/process integration executed through the repository's durable acceptance tests.
- Local Studio API and Vite frontend bound to loopback (`8766` and `4173`). The unrelated process already using Vite's default `5173` port was left untouched.
- Qdrant was exercised through the in-memory client adapter only; no Qdrant server was available. Ollama was unavailable. OpenAI was not called.
- Both M8 PostgreSQL containers were verified by their unique ownership labels and removed after browser acceptance. The task-owned Vite/Studio processes were stopped. No unrelated containers/services were stopped.

## Provider acceptance

### OpenAI

- Mocked SDK/HTTP contract tests cover bounded retries/timeouts, cancellation, malformed responses, error classification, request/model metadata, and token usage.
- The separate offline OpenAI SDK transport smoke passed (**1 passed**) using `httpx.MockTransport`; it made no network request. The unprivileged Windows runner stalled while creating the asyncio selector self-pipe, so it was rerun successfully with loopback socket access rather than omitted.
- New regression test reproduced that the client factory omitted an explicit API endpoint while `OPENAI_BASE_URL` could be inherited. The chat and embedding adapters now pass `base_url="https://api.openai.com/v1"`; focused provider and embedding suites passed **73 tests** after the fix.
- `OPENAI_API_KEY` was absent (presence only was checked; no value was printed). No live request was attempted, and no spend approval was needed or inferred.
- **Blocked:** live OpenAI generation and embeddings due to missing credentials. If credentials become available, obtain approval for a bounded paid smoke test before sending any request.

### Ollama

- Mock HTTP contracts cover chat and batch embeddings, request/response schemas, model identity, invalid/malformed results, timeout/error mapping, and safe endpoint behavior.
- No Ollama executable/service or already-installed model was available. No model was downloaded.
- **Blocked:** live generation, embeddings, model metadata, timing/cancellation against an actual Ollama service, recording/evaluation with live output.

## Semantic RAG and evaluation

- Disposable PostgreSQL reported pgvector **0.8.7**. Read-only vector plumbing and identifier guards passed against the real service; the adapter test uses fixed vectors, so this is PostgreSQL integration evidence, not embedding semantics.
- Qdrant in-memory cosine/euclidean score-contract tests passed. A live Qdrant server was unavailable.
- Deterministic Qdrant fixture example passed with one labeled sample: Recall@k **1.0**, Precision@k **1.0**, hit rate **1.0**, MRR **1.0**, nDCG **1.0**. Observed single-run timings were approximately **9.548 ms retrieval**, **0.187 ms embedding fixture**, and **10.011 ms indexing**. This uses deterministic fixed embeddings and a local deterministic answer provider; it is not a semantic-quality or capacity benchmark.
- Studio's deterministic fixture evaluation reported Recall@2 **1.0**, Precision@2 **0.5**, hit rate **1.0**, MRR **1.0**, and nDCG **1.0**. Citation membership was checked; semantic groundedness was correctly unavailable. Observed fixture latency was **8 ms**.
- Retrieval metric, citation, evaluator rubric/limitations, corpus/chunking/indexing, and export contract tests passed. Groundedness fixture behavior includes explicit unavailable results; it does not prove semantic grounding.
- **Blocked:** actual OpenAI/Ollama embedding generation, live semantic retrieval labels/metrics, model-generated answers and groundedness judgment, live Qdrant server acceptance. Do not present fixed-vector results as semantic RAG quality.

## Model comparison

- Deterministic comparison tests passed for consistent dataset use, repeated trials, model/config identity, token and latency fields, errors, structured-output validity, quality metrics, provenance, and export.
- These tests establish comparison-engine behavior only. Deterministic fake providers do not establish relative real-model quality.
- Browser workbench rendered RAG, groundedness, and comparison modes; its persisted diagnostics feed was empty and accurately showed “not recorded.”
- **Blocked:** real multi-model execution, quality/performance ranking, and live groundedness comparison because both providers were unconfigured.

## Simulation Lab, replay, and faults

Registered Studio scenarios were run locally, and the UI output matched the SDK run reports under `.agentrix/runs/<run-id>/report.json`:

- `refund-safe-001`: baseline and `timeout_after_commit` comparison each passed 2/2 assertions and showed one committed effect. This confirms the caller timeout was not mistaken for rollback.
- `support-policy-malformed-model-001`: baseline passed the `final_output` assertion; injected malformed output failed with zero effects.
- `support-policy-empty-retrieval-001`: baseline failed the expected `insufficient_evidence` gate; injected `empty_results` behavior satisfied its two expected assertions.
- Fault/reliability tests and repeated deterministic test profiles passed. Scenario evidence is local fixture evidence; no provider call was made.
- A synthetic no-fault recording for `unsafe-refund` produced run `1d7eb607-b6df-4a11-8f8e-3068ffc664d0`, recording `419c6265-dd2a-4531-b48c-7f4a7a8ae372`, with COMPLETE recording status, 3 interactions, and 1 effect. Regression `08ffd031-6c59-438a-ba10-25d99b05d674` replayed as MATCH (replay `6ee16eb8-8da7-4f0d-8ca2-fc20ddb2c86f`); the browser artifact importer showed MATCH, zero differences/diagnostics, and truthful unavailable assertion/final-state evidence.
- A timeout recording with a redacted idempotency key remained UNAVAILABLE under strict replay. This is the fail-closed behavior, not a replay fallback.
- A browser scenario using a retry policy incompatible with the pure `test.delay` handler returned `retry_safety_mismatch`. This was an observed rejection; no M7 policy or approval semantics were changed.

## Coordinator, worker, and debugger browser acceptance

- Full Rust tests ran against disposable PostgreSQL, including coordinator execution, retries, recovery, approval APIs, and worker-process acceptance. The spawned coordinator test helper was hardened to remove ambient `AGENTRIX_REDIS_URL`, which had made one integration test environment-dependent; the focused test then passed.
- A real remote Rust worker (`07c009d6-595b-4d82-b662-3f7036c031ca`) registered ACTIVE/available. The dashboard showed the active worker and health state.
- Browser workflow `m8-browser-remote-rust-20261027`, run `5eff3328-ebdb-49b1-bf7f-27216127ad52`, progressed from pending to completed through that worker. The persisted attempt records the worker ID, generation 1, fencing token 1, and success. The debugger displayed the selected attempt and one correlated `ok` span (100 ms); attempt duration was 197 ms.
- Overview reflected PostgreSQL/pgvector health and 1/1 successful workflow. It truthfully showed Redis unconfigured, Python worker state unknown, and P95 unavailable below the 20-run sample threshold.
- A persisted two-step success run (`6762c01a-cc95-4df7-920e-2e297c22732f`) showed a DAG, attempts, and 15 persisted timeline entries; refresh retained trace/step selection. Selected inspector views did not expose raw sensitive input/output. A separate intentionally incompatible retry-safety case failed as expected.
- **Limitation:** diagnostic capture is partial and explicitly reports unavailable or zero spans when no spans exist; M8 does not claim full instrumentation coverage. No approval-bearing M7 workflow was changed or exercised in browser acceptance.

## Checks and packaging

| Area | Result |
| --- | --- |
| Rust formatting | `cargo fmt --all -- --check` passed. |
| Rust lint | `cargo clippy --locked --workspace --all-targets -- -D warnings` passed. |
| Rust tests | `cargo test --locked --workspace` passed against disposable PostgreSQL, including approval integration 9/9, console API 5/5, console metrics 4/4, execution integration 20/20, remote execution integration 11/11, retry integration 20/20, worker-process acceptance 4/4, and PostgreSQL integration 27/27. Dedicated Redis hint tests 3/3 and worker-process acceptance were also run by the M8 harness. |
| Rust build | `cargo build --locked --workspace` passed after task-owned services were stopped. Windows emitted non-fatal incremental-cache hard-link fallback warnings. |
| Rust/Python process integration | Python durable end-to-end against Rust/PostgreSQL passed 2/2; real worker-process acceptance passed 4/4. |
| Redis integration | M8 Redis hint/security tests 3/3; `scripts/run_m62_acceptance.ps1 -Suite redis` outage/restart lifecycle 1/1. |
| Python safe optional profile | `uv run --no-sync --cache-dir .uv-cache pytest -q -ra --basetemp target/m8-pytest-final`: **740 passed, 15 skipped, 3 deselected**. Twelve skips require an explicitly configured durable/isolated PostgreSQL acceptance DSN; one M4.6 test requires its own disposable runner; one Chroma test was skipped because the vulnerable optional package was intentionally not installed; one pgvector test requires the isolated DSN. Chroma was excluded from the profile. |
| Focused provider/embedding | 73 passed, including the two endpoint-override regressions. |
| Python type/lint/format | After endpoint changes, Ruff check passed; Ruff format check passed for 253 files; mypy passed with no issues in 114 files. |
| CLI and package | `agentrix --help` passed. `uv build --all-packages --out-dir target/m8-dist` produced sdist and wheel; wheel install smoke imported CLI/package and reported version 0.1.0. |
| Frontend tests | `npm run test -- --run --pool=threads --maxWorkers=1`: **233 passed across 30 files**. Initial two-worker run had 198 passes plus two worker-start timeouts; serial run is the final result. |
| Frontend typecheck/lint/build | `npm run typecheck`, `npm run lint`, and `npm run build` passed. |
| Hosted CI | Not run. Local success is not hosted CI evidence. |

## Frontend performance

The previous production entry chunk measured **942.04 kB** (267.94 kB gzip) and triggered a Vite warning. Route-level lazy loading and chart splitting reduced the entry chunk to **338.24 kB** (104.13 kB gzip); the overview chunk is **407.77 kB** (118.16 kB gzip), and the remaining chunks are at most **55.03 kB**. The production build no longer emits the prior >500 kB chunk warning. The measurements are production build output, not browser network-transfer profiling.

## Security and release blockers

- `uv audit --locked` failed on the locked `chromadb==1.5.9`: eight audit findings include four unresolved advisory IDs (`PYSEC-2026-3815`, `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`), with no fixed versions reported. No suppression was added; CI skips installing Chroma but audits the full lockfile. This is a release blocker.
- OpenAI chat and embedding clients now pin the official `api.openai.com/v1` endpoint, preventing inherited `OPENAI_BASE_URL` from routing the configured key elsewhere. OpenAI-compatible gateways are not supported by these adapters in this implementation.
- Ollama chat/embedding clients validate loopback endpoints and disable environment proxies/redirects. Studio defaults live calls off, binds to loopback, validates local origins, and keeps provider configuration server-side. Frontend proxy strips authorization for Studio; coordinator forwarding is restricted by route policy.
- Secret redaction is field-name based. It redacts recognized secret fields; it does not detect secrets embedded in ordinary prompt/answer/document text. Do not place credentials in Studio request JSON, scenario content, prompts, or documents. This is a documented limitation, not comprehensive content scanning.
- Replay remains strict and may report unavailable where sensitive fields were redacted. Artifact import remains local/in-memory in the browser and does not upload the file.
- No public network exposure, AWS deployment, commit, or push occurred.

## Unresolved and deferred acceptance

1. OpenAI live generation/embeddings: blocked by missing key; no paid call attempted.
2. Ollama live generation/embeddings: blocked by absent executable/service/model; no download attempted.
3. Live semantic RAG and live groundedness: blocked because no real embedding or answer provider was available.
4. Live Qdrant server: unavailable; in-memory client contract only.
5. Real-model comparison and real provider latency/quality: blocked by unconfigured providers.
6. Hosted GitHub Actions run: not available in this session; CI changes have only local workflow/code inspection evidence.
7. Chroma dependency audit: unresolved release-security blocker; do not declare release-ready.
8. M8 does not claim production readiness, universal semantic grounding, complete trace capture, or exactly-once external effects.

M8 remains **in progress** until external provider evidence is supplied/approved as applicable and the release-security gate is resolved or explicitly risk-accepted. Missing live services do not invalidate the deterministic or process-integration evidence above.

## Reproduction commands

Run from the repository root. The acceptance runner creates uniquely labeled, loopback-bound test services and supports verified cleanup:

```powershell
scripts\run_m8_local_acceptance.ps1
scripts\run_m8_local_acceptance.ps1 -WithRedis -RunPythonVectorIntegrationTests
scripts\run_m8_local_acceptance.ps1 -OnlyExecutionIntegration
scripts\run_m8_local_acceptance.ps1 -OnlyPythonVectorIntegration
scripts\run_m62_acceptance.ps1 -Suite redis
```

For a held browser session, use `-KeepServicesForBrowser`; to verify remote Rust worker registration, add `-WithRustWorker`. Stop with Ctrl-C and confirm the runner removed only its run-labeled services. Do not use the shared M7 preview database or shared Redis.

The remaining local gates are:

```powershell
uv sync --locked --all-packages --extra durable --extra worker --extra otel --extra langchain --extra langgraph --extra openai --extra ollama --extra qdrant --extra pgvector --extra studio
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
uv run pytest
uv run agentrix --help
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked --workspace
cd web
npm ci
npm run typecheck
npm run lint
npm run test -- --run --pool=threads --maxWorkers=1
npm run build
```

The Python command above intentionally omits the Chroma extra because its locked dependency fails the audit. Run live OpenAI smoke only after checking key presence without printing it, then obtain explicit approval for a bounded paid request. Run Ollama live acceptance only when an executable and suitable preinstalled model are available; do not download a large model automatically.
