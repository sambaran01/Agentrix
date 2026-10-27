# Multi-provider LLM integration and Gemini acceptance plan

## Audit summary

The existing `ModelProvider` protocol and `ModelProviderRegistry` are the sole inference framework. OpenAI is an async Chat Completions adapter; Ollama is an async HTTP adapter. Managed calls already record normalized JSON and strict replay bypasses providers. Shared gaps are prior assistant tool-call history, structured-output requests, provider finish/metadata fields, model-dependent capability disclosure, Gemini retrieval embeddings, and configured studio bindings for three providers. Anthropic has no native embeddings. OpenRouter is OpenAI-compatible but selected-model capabilities vary. The package keeps provider SDKs optional.

The existing M8 roadmap definition is already in progress and is not this initiative. This plan uses a separately named multi-provider initiative and leaves M7/M8 status and semantics unchanged.

## Shared provider contract (root owns)

- Additive, strict, bounded contracts: structured-output specification, assistant tool-call history, optional provider tool-call IDs, finish reason, safety status, and allowlisted provider metadata.
- Explicit capability errors and capability declarations; adapters expose only implemented features. OpenRouter model-dependent tool/JSON support is reported as conditional/unknown at model level.
- Add Gemini, Anthropic, and OpenRouter to the existing registry/configuration path and preserve execution-time environment credential resolution.
- Preserve old recording schemas and strict replay. New contract fields default away for existing serialized requests/responses; version any newly persisted information if needed.

## Sequential phases and file ownership

1. **Contracts and regression guard (root):** `managed/models.py`, `managed/errors.py`, `managed/providers.py`, managed exports, recording/replay compatibility, focused tests. Acceptance: legacy payload/replay tests pass; unsupported capabilities fail closed; no secret serialization.
2. **Native providers (parallel):** Gemini agent owns `managed/gemini.py`, `integrations/gemini_embeddings.py`, Gemini tests; Anthropic/OpenRouter agent owns `managed/anthropic.py`, `managed/openrouter.py`, their tests. Root owns shared contracts and packaging. Acceptance: mock HTTP/SDK contracts, bounded retry/timeout, safe errors, cancellation, normalization, and replay.
3. **Registry, embeddings and dependencies (root):** provider exports, optional extras/lock, environment configuration, studio server contracts/bindings. Acceptance: all adapters resolve through the existing registry; optional SDK imports remain lazy; Gemini embedding model/dimension profiles cannot mix.
4. **Harness, evaluation and RAG (root):** provider-backed evaluation/comparison and Gemini embedding path, real-vs-mock provenance, tests and artifacts. Acceptance: fixed datasets across provider configurations, strict replay, metrics only from observed evidence.
5. **Models & Providers UI (dashboard agent):** owns `web/src/features/providers/**`, `web/src/lib/studio-api.ts`, provider page tests. Root owns Python API contracts. Acceptance: credential presence, reachability, invocation status and model-conditional capabilities remain distinct; no calls on page load and no credentials in browser.
6. **Docs and integrated acceptance (root + reviewers):** architecture/configuration/acceptance docs, README and nonconflicting roadmap entry, package/frontend/security checks. Live Gemini is run only after explicit user authorization; Anthropic/OpenRouter paid calls remain unapproved.

## Verification strategy

Start with focused red/green contract tests, then provider-specific mock tests, embedding/profile and strict replay tests, evaluation/comparison and studio API tests, frontend tests/typecheck/lint/build, Python quality/package checks, and security scan. Record actual outputs, distinguishing mocks from live inference. Do not claim hosted CI. Never read or print secret values. Do not download models, commit, push, deploy, or change M7 semantics.

## Live-call gate

Before any Gemini network request, check only whether `GEMINI_API_KEY` is configured, select a documented model, bound the requests/tokens, estimate cost where provider pricing is available, and request explicit approval. Without authorization, mocked and offline acceptance continues and the live suite is reported as blocked.
