# Multi-provider acceptance

**Date:** 2026-10-27

**Revision:** `146ee694d082d056fab83e679c458808c11b2584`

**Worktree:** dirty; multi-provider and pre-existing local M8 work are uncommitted. No commit, push, deployment, or model download was made. The bounded Gemini suite, a separately authorized Gemini smoke, an OpenRouter adapter smoke, and a direct OpenRouter HTTP smoke were interrupted without successful response evidence; whether their requests reached the providers is unknown.

> **Current dependency status (2026-10-28):** The `chroma` extra and Chroma
> dependency in the `rag` extra have been removed. The `rag` extra now installs
> Qdrant and pgvector; do not use `agentrix[chroma]`. The Python lock audit now
> passes after Chroma removal. The Rust RSA advisory remains in the lockfile but
> is in the inactive SQLx MySQL dependency path. See
> [release security findings](RELEASE_SECURITY_FINDINGS.md). Historical counts
> and findings below describe the 2026-10-27 acceptance run.

## Disposition

The Gemini, Anthropic, and OpenRouter adapters, Gemini embeddings, shared managed-contract changes, recording/replay integration, evaluation/comparison integration, Models & Providers management UI, and CI/package updates are implemented. Local mocked, fixture, and offline integration acceptance passes as listed below. Live provider acceptance is **blocked**, so this is not a live-model or release-security acceptance.

This initiative is separately tracked from M7 and M8. It does not change M7 policy or approval semantics and does not resolve the existing M8 gates.

## Implemented scope

- Gemini uses Google's official Gen AI SDK lazily, with explicit capabilities, normalized messages/tool calls/usage/finish/safety metadata, bounded retries and timeouts, and sanitized provider errors. Tool and structured-output JSON Schemas use the SDK's `parameters_json_schema` and `response_json_schema` fields so JSON Schema properties and lowercase types are preserved. Gemini 3 sampling limitations and mandatory tool-call thought signatures fail closed. Parallel calls preserve the first-call signature through schema-v7 recordings and strict replay.
- Anthropic uses the official Messages SDK/API. The configured SDK 2.x uses API version `2026-10-21`; removed `temperature` and `top_p` parameters are rejected before client creation. OpenRouter uses its own API key and fixed compatible endpoint.
- Gemini embeddings use the managed embedding profile, document/query task types, ordered batch validation, bounded dimensions and vector-profile identity. Anthropic Messages and OpenRouter Chat Completions use the same managed provider registry; OpenRouter credentials and fixed endpoint remain isolated from OpenAI.
- Provider calls continue through the existing Agentrix session, fault injection, recording, strict replay, evaluation, and comparison boundaries. Provider keys are resolved at execution and are not serialized into recordings or returned by Studio metadata.
- Models & Providers lists the five adapters, configured model/credential presence, capabilities, embedding support, endpoint reachability, and invocation status separately. Page load does not invoke providers; endpoint health is an explicit, bounded action behind the server live-call gate. The OpenAI/OpenRouter health probes use streaming responses and close the catalog body without reading or parsing the catalog.

See [architecture](MULTI_PROVIDER_ARCHITECTURE.md), [configuration](PROVIDER_CONFIGURATION.md), and the implementation plan at `docs/superpowers/plans/2026-10-27-multi-provider-llm-integration.md`.

## Verification evidence

| Gate | Result |
|---|---|
| Earlier broad focused provider/RAG/Studio profile | **235 passed** in 16.00 s. This earlier run covered the then-current contracts, embedding/RAG, managed runtime, and Studio. It predates the latest Gemini JSON Schema wire-contract correction and is retained as historical evidence, not as verification of that change. |
| Fresh consolidated provider-to-harness/RAG/Studio regression | **281 passed** in 32.53 s. Includes Gemini, Anthropic, OpenRouter, provider response parsing, official SDK fake HTTP, Gemini embeddings, strict recording/replay, RAG/evaluation, and provider Studio API. Fake-HTTP transport tests now total **14**, including SDK tool-call response shapes. A separate three-provider managed-session test records one tool call per adapter, replays twice with strict replay, verifies one provider request total, and checks fixture credentials are absent from recordings. |
| Official SDK and pgvector-query transport acceptance | **14 passed** in the SDK HTTP file: Google Gen AI 2.33.0 generation, tool/schema request serialization, and batch/query embeddings; Anthropic 2.3.0 Messages and tool/schema serialization; OpenAI SDK 3.39.0 for OpenRouter text, tool, and JSON response-format serialization. Gemini query embeddings passed through `PgVectorRetriever` with a matching profile and mocked read-only database. No provider network calls or real PostgreSQL instance. |
| RAG judge portability regression | `tests/test_rag_dataset_evaluation.py`: **19 passed**. Captured request verifies Gemini-compatible sampling omission and the 64-token output cap. |
| Full Python core profile | **835 passed, 38 skipped, 9 deselected** in 51.67 s, freshly rerun after endpoint streaming and Gemini signature validation changes. The 38 skips are explicitly optional profiles (pgvector, LangChain/LangGraph, OpenTelemetry, Qdrant, Chroma, disposable PostgreSQL, and provider-related integrations); they are not counted as passing. The repository default excludes `live` tests. The sandbox blocks normal Windows `socketpair` initialization and its global pytest temp directory; this run used a 10 ms polling `SelectorEventLoop` and isolated workspace `--basetemp`, without deselecting the core suite. |
| Anthropic provider contract suite | **21 passed**, including pre-client rejection of sampling parameters removed by the current Messages API version. |
| Gemini live-gate checks | **6 skipped** when opt-in was off; **6 skipped** with opt-in and a placeholder key but missing approved chat model; **6 skipped** with opt-in and a placeholder key but missing approved embedding model. The placeholder was not a credential; these tests made no provider request. |
| Ruff | Fresh `ruff check .` and `ruff format --check .` passed (**273 files**). |
| Mypy | Fresh targeted `mypy --strict` passed for nine changed provider/model/Studio source files: `managed/errors.py`, `managed/models.py`, `managed/providers.py`, `managed/gemini.py`, `managed/anthropic.py`, `managed/openrouter.py`, `studio/providers.py`, `studio/contracts.py`, and `studio/service.py`. Full `mypy packages/python-sdk/src` remains **blocked** with 9 missing optional-dependency diagnostics in `telemetry.py`, `integrations/langchain.py`, and `examples/python_worker.py` (`opentelemetry.sdk`/OTLP, `langchain_core`, and `langgraph` are absent from the local core environment). |
| Frontend | Fresh serial `npm run test -- --run`: **30 files, 240 tests passed**. `npm run typecheck`, `npm run lint`, and `npm run build` passed. |
| Browser page acceptance | **Blocked by sandbox loopback isolation.** Vite started on `127.0.0.1:5174`, but the in-app browser returned `ERR_CONNECTION_TIMED_OUT`; the Studio API loopback probe was denied by socket permissions. Port 5173 was already occupied, so that listener was left untouched. No provider health or Test Connection action was sent. The API/component tests above remain the available frontend evidence. |
| Production bundle | Fresh build emitted separate `overview-page` (407.77 kB), `index` (338.24 kB), and `evaluations-page` (50.76 kB) chunks; the old single ~942 kB chunk is no longer present. The updated provider page is 17.12 kB. |
| CI/package audit | Local workflow YAML validation passed. A separate isolated wheel audit reported successful core/extras wheel builds and install/CLI/import smoke checks; its provider contract run was **68 passed**. A fresh final source-distribution and wheel build also passed with a workspace-local uv cache. This is local evidence, not a hosted Actions run. |
| CLI / diff | Fresh `.venv\Scripts\agentrix.exe --help` passed. Final `git diff --check` found no whitespace errors; Git emitted only its configured CRLF conversion advisories. |
| Frontend dependency audit | `npm audit --package-lock-only`: **0 vulnerabilities**, 303 dependencies (audit report). |
| Python dependency audit | `uv audit --locked` exited 1: 8 records across 4 Chroma advisory IDs (`PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, `PYSEC-2026-3815`); no fixed versions were reported. Chroma was not enabled as an acceptance workaround. |
| Rust dependency audit | `cargo audit` exited 1 on `RUSTSEC-2023-0071` for locked `rsa` 0.9.10; no patched version was listed. `cargo tree --locked --offline --workspace --all-targets -i rsa` printed no active workspace dependency path. This is not a clean lockfile audit. |
| Security follow-up | Independent review found no Critical/High issue in provider host/key isolation, call gating, or secret redaction. Two P2/P3 issues were fixed and retested: OpenAI/OpenRouter health checks now close streamed catalog responses without consuming the body; Gemini thought signatures are bounded and canonical base64 at the managed model boundary, with byte-form SDK signatures normalized to that representation for recording/replay. |
| Hosted CI / Rust regression | Hosted CI was not run. This provider initiative made no Rust source changes; the existing M8 Rust evidence remains in its separate report. |

The full Python and focused commands used the existing `.venv` and no package install. Optional integrations missing from this core environment are represented as skips, not passes. The isolated packaging results and dependency audit details are in `tasks/multi-provider-ci-security-audit.md`.

## RAG and comparison evidence

Offline tests cover embedding contracts, profile/dimension validation, Gemini query embedding compatibility with a matching pgvector profile and mocked read-only query, deterministic retrieval and metrics, answer/citation checks, groundedness rubric behavior, comparison datasets/trials, failure provenance, and artifact export. Pgvector remains a read-only adapter over a prepopulated table; this mock does not establish real PostgreSQL acceptance or corpus ingestion. The groundedness judge request keeps its 64-token output bound but leaves sampling controls unset because Gemini 3 and the current Anthropic Messages API reject them. The judge remains fallible and provider-default generation may vary. These results are fixture/mock evidence.

No real Gemini embedding, vector indexing, retrieval, answer, groundedness judge, or model-comparison request was made. `qdrant-client` is unavailable in both checked local environments; the bounded Gemini RAG test uses in-memory Qdrant when that optional package is installed. The live harness records Recall@k, Precision@k, MRR, nDCG, retrieval/indexing/embedding/end-to-end latency, judge rubric identity and limitations, but there are **no live values to report**. The real-model comparison target has not been run; the offline deterministic reference is not model-quality evidence.

## Provider/live status

The earlier final process-environment check found no provider credentials; the user subsequently configured `GEMINI_API_KEY` in the ignored local `.env`. Presence was confirmed without displaying the value. The `ollama` executable and `qdrant-client` were unavailable at preflight. No model was downloaded.

- **Gemini:** implemented and contract-tested. The user explicitly authorized the bounded live suite: at most 6 generation calls with 129 requested output tokens total, plus 2 embedding calls over 3 texts. The attempt and its evidence are recorded below. The bounded suite also requires the optional Qdrant extra to run its RAG case.
- **Anthropic:** implemented and mock/contract-tested; live calls remain unapproved and are not claimed.
- **OpenRouter:** implemented and mock/contract-tested. The user requested a one-call check with `recursive/flint-v1.0:free`; its catalog page is listed as free, but the request produced no result before interruption. See the smoke evidence below; live availability is unverified.
- **OpenAI and Ollama:** existing adapters remain in the unified registry and pass the regression profile; no live call was attempted.
- **Dashboard:** offline API/component coverage passed; no live Test Connection was sent. Browser page loading was attempted and blocked by the sandbox's loopback isolation described above.

## Live Gemini acceptance attempt

| Measure | Evidence |
|---|---|
| Harness and approved models | `tests/live/test_gemini_live.py`; chat model `gemini-3.8-flash`; embedding model `gemini-embedding-001`. |
| Authorized upper bound | 6 generation calls, 129 requested output tokens total, and 2 embedding calls over 3 texts. Qdrant-backed RAG was excluded because `qdrant-client` was unavailable at preflight. |
| Invocation outcome | The command was launched with the configured credential and approved model IDs. It remained silent for several minutes and was interrupted. The process is no longer running. |
| Test evidence | No pytest summary, exit code, or `.agentrix/gemini-live-acceptance.xml` JUnit report was produced. No per-test completion or provider metrics can be established. |
| Actual request count | **Unknown.** The absent report does not prove that zero requests reached Google, so this is not reported as zero calls or as a pass. No retry was made because doing so could exceed the authorized total if the interrupted run sent some requests. |
| Latency, usage, errors, and charges | **Unavailable.** There is no per-call artifact from which to report these values or estimate charges. No free-tier or zero-cost claim is made. |
| Inference, structured output, tool calling, embeddings, recording/replay, evaluation, dashboard action | **Not verified live.** The harness contains these checks, but no completed test results were captured. |
| Real semantic RAG | **Not run.** `qdrant-client` was unavailable at preflight; fixture/mock RAG evidence above is separate and does not establish live retrieval. |

The live attempt is **indeterminate**, not a provider pass or a confirmed zero-call failure. The credential value was not printed or written to tracked files. Because possible requests from the interrupted process cannot be counted, a new live run needs a fresh authorization and a way to capture a completed test report before it is attempted.

## One-call Gemini connectivity smoke

The user subsequently authorized a temporary `hi hello` check. One `GeminiProvider.generate` invocation was made for `gemini-3.8-flash`, with the prompt `Reply with exactly: hi hello`, an 8-token output cap, a 15-second adapter timeout, and adapter retries disabled. The credential was loaded from the ignored local `.env` into the process environment and was not printed.

The invocation produced no output or response after approximately 60 seconds and was interrupted. **One adapter invocation was initiated; whether an HTTP request reached or was accepted by Google is unknown.** There is no response, provider error category, request ID, token usage, or provider latency to report; the approximately 60-second wait is only local elapsed time. Charges cannot be estimated. No second smoke request was made. This does not verify that the API is replying, and it does not resolve the incomplete bounded suite above.

## One-call OpenRouter model smoke

The user requested a check and use of `recursive/flint-v1.0:free`. OpenRouter's [model listing](https://openrouter.ai/recursive/flint-v1.0%3Afree) identifies that exact model and lists its token pricing as free, with tool calling and JSON-schema structured output support. One Agentrix `OpenRouterProvider.generate` invocation was initiated with this model, prompt `Reply with exactly: hi hello`, an 8-token output cap, a 20-second adapter timeout, and retries disabled. The configured `OPENROUTER_API_KEY` was loaded from the ignored `.env` for this process without displaying its value.

The call produced no output or response after more than 40 seconds and was interrupted. **One adapter invocation was initiated; whether an HTTP request reached or was accepted by OpenRouter is unknown.** No provider response, error category, request ID, token usage, provider latency, or charge is available. The process exceeded the configured adapter timeout without returning evidence. No retry was made; the model's catalog price is listed as free, but successful access and account limits were not verified.

A second, one-request direct HTTP smoke used OpenRouter's documented `POST /api/v1/chat/completions` endpoint with the same model and prompt, an 8-token output cap, and HTTPX connect/read timeouts of 8/12 seconds. It also produced no result after more than 35 seconds and was interrupted. A separate local Python startup check returned successfully, but the network request's exact failure point is undetermined. **Whether this HTTP request reached OpenRouter is unknown.** No status code, response, usage, latency, or charge was captured. No additional request was made.

## Bounded Gemini approval gate

The six-test suite is marked `live` and excluded by normal pytest. It requires all of these in the process environment:

- `AGENTRIX_RUN_GEMINI_LIVE=1`
- nonblank `GEMINI_API_KEY`
- `AGENTRIX_GEMINI_MODEL=gemini-3.8-flash`
- `AGENTRIX_GEMINI_EMBEDDING_MODEL=gemini-embedding-001`

These are currently documented Gemini API models: [Gemini 3.8 Flash](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash) and the stable [Gemini Embedding 001](https://ai.google.dev/gemini-api/docs/models/gemini-embedding-001). The embedding model has a different vector space from Gemini Embedding 2, so indexes must remain model-profile-specific.

Any absent or different model selection skips the **entire** suite, including the standalone embedding test. The SDK attempts each request once; chat adapter retries are zero and calls have 20-second timeouts. If `qdrant-client` is available, the upper bound is **8 generation requests** with at most **257 requested output tokens** and **4 embedding requests covering 6 fixed texts**. Without Qdrant, the RAG test skips and the upper bound is **6 generation requests**, **129 requested output tokens**, and **2 embedding requests covering 3 texts**. The test function call is inspected, never executed. Managed RAG replay is strict and repeated twice; the separate groundedness judge call is direct and not part of that recording.

The output-token component alone would be about $0.000964 at Google's listed Gemini 3.8 Flash paid output rate through 2026-12-31, or about $0.001928 from 2027-01-01. Input tokens may also be billed, account tier/limits are unknown, and current Google pricing documentation does not list `gemini-embedding-001`; a complete monetary cap cannot be guaranteed. Confirm account limits and explicitly approve possible charges before enabling the suite. See Google's [Gemini 3 guide](https://ai.google.dev/gemini-api/docs/generate-content/gemini-3), [model documentation](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash), and [pricing](https://ai.google.dev/gemini-api/docs/pricing).

After configuring the credential privately and approving the model pair and request budget, the local PowerShell setup is:

```powershell
$env:GEMINI_API_KEY = "YOUR_KEY"
$env:AGENTRIX_GEMINI_MODEL = "gemini-3.8-flash"
$env:AGENTRIX_GEMINI_EMBEDDING_MODEL = "gemini-embedding-001"
$env:AGENTRIX_RUN_GEMINI_LIVE = "1"
try {
    uv run pytest -o addopts= -m live tests/live/test_gemini_live.py -q --tb=short
} finally {
    Remove-Item Env:AGENTRIX_RUN_GEMINI_LIVE -ErrorAction SilentlyContinue
}
```

To include the real Gemini embedding + local Qdrant RAG case, install the optional `gemini` and `qdrant` extras from a trusted package source. The `rag` aggregate now installs Qdrant and pgvector and does not include Chroma. Only the user should configure the private key and authorize possible charges.

## Remaining blockers

1. The authorized Gemini suite has no completed report; its request count and outcomes are unknown. The separately authorized one-call connectivity smoke also timed out without a response, so API connectivity remains unverified. Do not retry without fresh authorization and reliable run completion capture.
2. The Qdrant extra was absent during the 2026-10-27 acceptance run, so that run did not execute real embedding/index/retrieval/RAG acceptance. The 2026-10-28 packaging audit installed the Qdrant extra, but no live semantic-provider acceptance was performed.
3. Anthropic live credentials/approval remain absent. OpenRouter's key was configured for the smoke attempts, but neither the adapter nor direct HTTP attempt completed with evidence; live availability and account access remain unverified.
4. Full local mypy needs the optional OpenTelemetry/LangChain/LangGraph dependencies; current hosted CI status is unknown.
5. The 2026-10-27 run reported Chroma and Rust RSA advisories. Chroma has since been removed from supported installs and the current Python lock audit passes; the Rust RSA lockfile advisory remains unresolved. See the dated current status above and the linked security findings.
6. Production readiness is not assessed.

M7 remains unchanged. The multi-provider roadmap entry remains **acceptance in progress** until the live/blocked evidence is resolved; the existing M8 status is unchanged.
