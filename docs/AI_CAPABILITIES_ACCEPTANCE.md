# Agentrix AI Capabilities Expansion — Acceptance Report

**Date:** 2026-10-27
**Scope:** Approved AI capabilities and developer experience initiative through Tasks 1–16.
**Disposition:** Implementation and available local acceptance are complete. External provider, optional dependency, and coordinator-dependent evidence is explicitly classified below; no live paid provider call, model download, AWS deployment, commit, or push was made.

> Historical initiative snapshot. M8 subsequently refreshed the local integration, coordinator/browser, replay, packaging, and security evidence; consult [the M8 live integration acceptance report](M8_LIVE_INTEGRATION_ACCEPTANCE.md) for current environment status. Older environment-specific statements below are preserved as the original initiative record.

## Capability matrix

| Capability | Implementation and evidence | Acceptance status / limitation |
| --- | --- | --- |
| OpenAI chat provider | Hardened async adapter, bounded retries/timeouts, typed sanitized errors, response/usage mapping, and mock transport/contract tests. | **Implemented; mocked verification passed. Live verification blocked:** `OPENAI_API_KEY` is absent. |
| Ollama chat provider | Optional loopback adapter, bounded requests, cancellation, health/model listing, safe errors, and strict replay support. Mock HTTP suite passed. | **Implemented; mocked verification passed. Live verification blocked:** no Ollama executable or configured model; an explicit browser health check reported failure. No generation or model pull occurred. |
| OpenAI and Ollama embeddings | Optional batch adapters, model identity/dimension/profile validation, bounded payloads, failure mapping, and deterministic fixture embeddings. Provider contract tests passed. | **Implemented; mock verification passed. Live embeddings blocked** by absent OpenAI credentials and absent Ollama/model. |
| Semantic RAG pipeline | Explicit chunking, stable corpus/chunk identities, corpus manifests, profile-bound vector indexing/retrieval, Qdrant example, provenance, and separate indexing/query operations. | **Implemented; deterministic and contract coverage passed. Live Qdrant/real-embedding path blocked:** `qdrant-client` is not installed and optional-extra resolution could not reach the package index. |
| RAG metrics | Recall@k, Precision@k, hit rate, MRR, nDCG, latency, citation/answer evidence, dataset aggregation, and unavailable states. | **Verified deterministically in browser** against a one-sample supplied ranking: Recall@2 1.0, Precision@2 0.5, hit rate 1.0, MRR 0.5, nDCG@2 0.631. The supplied fixture carried latency `7 ms`; it was not a live retrieval timing measurement. |
| Groundedness judge | Versioned groundedness API and artifacts; opt-in provider/model selection, disclosure, bounded evidence, sanitized storage without raw query/answer. | **Implemented and mock/API tested. Live judgment blocked:** no configured provider and live-call gate disabled; no judge request was sent. Model-judged scores are not objective ground truth. |
| Multi-model comparison | Dataset runner, repeated trials, bounded calls, seed provenance where supported, measured latency/usage only when returned, artifact export, and failed-case evidence. | **Engine tests passed. UI setup verified; live comparison blocked:** Studio registry returned zero configured models, so its run control was disabled. No superiority claim is made. |
| Fault injection | Added model/retrieval/tool fault cases and strict offline reconstruction/recording coverage; existing commit/timeout/replay contracts remain intact. | **Verified by regression tests** including fault matrix and recording/replay cases. |
| Simulation Lab | Real scenario catalog and explicit baseline-versus-injected runs through local Studio. | **Browser acceptance passed:** `refund-safe-001` baseline and injected runs both passed 2/2 assertions and recorded one committed effect each; returned duration delta was +0 ms. Results are local simulation evidence. |
| Trace debugger | Real Traces route, bounded filters, deep-link selection and three-panel attempt/debugger composition with unavailable/partial evidence states. | **Route and component tests passed. Browser page reported coordinator unavailable**, so no persisted workflow trace could be inspected in this environment. |
| Replay & regression | Bounded local artifact validation/rendering, evidence comparisons, provenance and clear imported-inspection versus replay-execution labels. | **UI/component tests passed; browser route opened.** No saved versioned regression artifact was imported during browser acceptance, and the UI does not execute replay. Strict replay remains covered by SDK regression tests. |
| Evaluation dashboards | Persisted evidence view plus deterministic RAG, gated groundedness and bounded model-comparison workbenches; tables expose chart data accessibly. | **Browser acceptance passed** for deterministic RAG evaluation. Provider-dependent workbenches correctly stayed unavailable/disabled with the empty provider registry. |
| Models & Providers | Server-side adapter metadata, capability/secret-presence reporting, explicit local health/live actions, and truthful missing usage/dimension states. | **Browser acceptance passed:** two adapter definitions shown; zero configured providers/models and live-call gates. Ollama health check failed safely. No credential value was exposed. |
| Developer usability | Ctrl+K command palette/search, route navigation, saved bounded workflow filters, keyboard behavior, contextual unavailable actions, deep links, and responsive/accessibility states. | **Browser acceptance passed** for Ctrl+K search of “Models” and navigation to Models & Providers; frontend coverage passed. |
| M7 / AWS boundaries | No M7 policy/approval source or migration path was changed. No AWS/Terraform code or infrastructure was added or deployed. | **Preserved.** No commit or push was made. |

## Verification evidence

## SDK and local API surfaces

- `agentrix.managed.ollama.OllamaProvider` implements the existing managed model-provider contract; the existing OpenAI provider contract remains the adapter for OpenAI chat.
- `agentrix.integrations.openai_embeddings.OpenAIEmbeddings` and `agentrix.integrations.ollama_embeddings.OllamaEmbeddings` implement explicit real embedding providers. `agentrix.rag.embeddings` provides shared profiles, provider selection and vector validation while retaining deterministic fake embeddings for tests.
- `agentrix.rag.chunking.chunk_text`, `agentrix.rag.corpus.build_corpus`, and `agentrix.rag.indexing.index_corpus_qdrant` provide bounded ingestion, versioned manifests and explicit indexing. Existing `evaluate_retrieval`, `evaluate_rag_dataset`, `evaluate_answer`, and `evaluate_with_judge` provide retrieval metrics and separately labeled judge evidence.
- `agentrix.evaluation.compare_models` accepts typed datasets, targets and bounded configuration; `read_model_comparison_artifact` / `write_model_comparison_artifact` handle versioned comparison evidence.
- `agentrix.studio.create_app`, `StudioSettings`, and `StudioProviderBinding` expose the optional loopback API. Routes cover registered scenarios/runs, provider metadata and explicit health/test requests, deterministic RAG evaluation, gated groundedness, and model comparison. Request schemas and artifact limits are documented in `docs/STUDIO_API.md`.

### Python

- `uv sync --all-packages --cache-dir .uv-cache` — passed.
- Installed-dependency regression run — **582 passed, 33 skipped, 3 deselected**. The run used a test-only Windows selector-loop harness and excluded tests that require unavailable optional integrations, Qdrant package-backed tests, and the blocked vector-profile async test described below.
- Initiative-focused provider, Studio API, embedding contract, RAG metric, model comparison, fault, managed runtime and recording tests — **252 passed, 4 skipped**.
- `ruff check .` — passed.
- `ruff format --check .` — passed (248 files).
- `mypy packages/python-sdk/src/agentrix/studio` — passed (9 source files).
- `agentrix --help` — passed and listed the local `studio` command.
- Full `mypy packages/python-sdk/src` — **blocked by absent optional dependencies**: `langchain_core`, `langgraph`, and OpenTelemetry SDK/exporter stubs are not installed (9 import/subclass diagnostics in 3 files).
- A full optional-extra sync was attempted and failed while resolving `tzdata==2026.5` through the `psycopg` extra because DNS/network access to the package index was unavailable. The base workspace sync succeeded.
- Unfiltered `pytest` collection cannot complete with the installed dependency profile: five modules require missing `psycopg`, LangChain/LangGraph, or OpenTelemetry packages. Qdrant-specific indexing tests also require absent `qdrant-client`. `tests/test_vector_profiles.py` stalls at an `asyncio.to_thread` boundary under this restricted Windows selector-loop sandbox; it was isolated and excluded from the broad run. These are not reported as passed.
- Live provider tests were not run. No paid API request or model download was attempted.

### Frontend

- `npm run test -- --run` — **30 files, 233 tests passed**.
- `npm run typecheck` — passed.
- `npm run lint` — passed.
- `npm run build` — passed. Vite reported a non-blocking minified JS chunk of about 942 kB (about 268 kB gzip), above its 500 kB advisory threshold.

### Local browser acceptance

Using the local Vite console and loopback Studio API:

- Simulation Lab loaded 17 trusted registered scenarios and executed the safe refund comparison; both real simulator runs passed, with 2/2 assertions and one committed effect apiece.
- Deterministic RAG workbench submitted one bounded synthetic ranking fixture and rendered returned provenance, metric evidence and per-query results. No model-provider call was made.
- Models & Providers rendered both adapter definitions, no configured model/secret, and disabled live-call gate. Explicit Ollama model-list health returned a safe failure; no generation or download ran.
- Groundedness judge displayed the provider data-sharing/cost disclosure and disabled submission because no live-enabled model was registered.
- Multi-model comparison showed no registered targets and disabled execution.
- Ctrl+K opened the command palette; searching “Models” and pressing Enter navigated to Models & Providers.
- Traces displayed the truthful coordinator-unavailable state. Replay displayed the local-only versioned artifact import flow and clarified it does not execute an agent.
- Overview displayed coordinator metrics as unavailable rather than substituting values.

## Security and dependency review

- Provider secrets remain server-side; provider metadata exposes only safe configuration/capability presence. Studio live operations are explicit and bounded; the server live-call gate remained disabled.
- Groundedness transmits query, candidate answer and evidence text only after a configured provider, server opt-in and explicit UI acknowledgment. This path was not enabled or invoked.
- Ollama endpoint remains loopback-only; the local health request is a model-list request and does not generate or pull models.
- Chroma remains optional and was not used. Current OSV entries still report ChromaDB 1.5.9 affected for the listed 2026 authorization/code-injection advisories, including a critical pre-authenticated issue and high-severity cross-tenant authorization issues. Chroma was not enabled as a workaround. See [OSV PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311), [CVE-2026-45830](https://osv.dev/vulnerability/CVE-2026-45830), [PYSEC-2026-3813](https://osv.dev/vulnerability/PYSEC-2026-3813), [PYSEC-2026-3814](https://osv.dev/vulnerability/PYSEC-2026-3814), and [PYSEC-2026-3815](https://osv.dev/vulnerability/PYSEC-2026-3815).
- Review found no M7 source or migration changes and no AWS/Terraform/deployment changes.

## Remaining external acceptance blockers

These do not block the implementation or deterministic local test profile; they do block claims of live provider/RAG/coordinator acceptance:

1. Supply an OpenAI API key/model and explicit approval for any potentially billable live request to verify OpenAI inference and embeddings.
2. Install/start Ollama and provide an already-installed model to verify live chat and embeddings. No model was downloaded.
3. Restore package-index DNS access to install the Qdrant and other optional test extras, then run Qdrant-backed live-vector acceptance. Do not silently enable Chroma until the advisories are resolved and reviewed.
4. Start the Rust coordinator with its supported local PostgreSQL state to verify persisted trace/debugger browser flows. The coordinator was unavailable here; M7 remains out of scope.
5. Resolve or run the Windows `asyncio.to_thread` vector-profile test under a supported event-loop environment, and install optional LangChain/LangGraph/OpenTelemetry dependencies before claiming those full-suite/mypy checks.

## Changed implementation areas

- Python SDK: `managed/`, `rag/`, `evaluation/`, `integrations/`, `recording/`, `replay/`, `simulation/`, and new `studio/` APIs, adapters, contracts and artifact handling.
- Python tests/examples: provider, embedding, RAG, comparison, fault, Studio, replay and security regressions under `tests/` and `examples/rag/`; new RAG scenario fixtures under `scenarios/rag/`.
- Web console: app navigation/shell and new `features/simulation/`, `features/traces/`, `features/providers/`, evaluation workbench, workflow debugger/filtering, replay comparison and shared Studio API client.
- Documentation: README, architecture/API/decision docs, Studio security/API, provider setup, RAG, model comparison, and this acceptance report.

No release-readiness or public-v1 claim is made by this report.
