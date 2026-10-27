# Multi-provider integration task ledger

- [x] Shared additive model/capability/error contract and compatibility tests.
- [x] Gemini inference, function calling, structured output, errors, metadata, cancellation; Gemini 3 thought signatures fail closed and replay through schema v7.
- [x] Gemini embeddings, batch ordering, task types, dimension/profile validation.
- [x] Anthropic async Messages adapter and provider-specific response/error handling.
- [x] OpenRouter adapter with isolated credential and fixed endpoint.
- [x] Existing registry/configuration, optional dependencies, exports, and lockfile.
- [x] Recording/replay, simulation faults, evaluation/comparison, and RAG integration (offline contract/fixture evidence; no real-provider RAG claimed).
- [x] Official provider SDK serialization/response parsing through fake HTTP transports for Gemini inference and embeddings, Anthropic Messages, and OpenRouter Chat Completions; Gemini query embeddings also pass the pgvector read-only query contract with a mocked database. No provider network calls or live pgvector DB claim.
- [x] Models & Providers API and dashboard changes (API/component tests; no live Test Connection claimed).
- [x] Explicit cloud endpoint health checks for OpenAI, Gemini, Anthropic, and OpenRouter; separate endpoint reachability from model invocation, require configured nonblank credentials and server opt-in, keep checks off page load and `/test`, and stream OpenAI/OpenRouter catalog headers without consuming response bodies.
- [x] Canonical bounded base64 validation for Gemini thought signatures, with official SDK byte signatures normalized into recordable/replayable metadata; strict replay remains offline.
- [x] Anthropic/OpenRouter conditional tools, structured output, and seed support now require an exact model capability declaration; undeclared features fail before client use and Studio displays configured declarations without probing providers.
- [x] Documentation, roadmap reconciliation, local security/dependency audit, and feasible offline regression; release-security and full mypy remain blocked as documented.
- [ ] Gemini bounded live acceptance is blocked pending explicit approval and a privately configured key/model pair; Anthropic/OpenRouter live calls remain unapproved.
