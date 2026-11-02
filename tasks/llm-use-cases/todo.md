# LLM Engineering Workflows — Task Checklist

- [x] Map all seven use cases to APIs, UI and evidence provenance.
- [x] Add judge injection-boundary, artifact-redaction and disabled-live-gate tests.
- [x] Add bounded Studio execution/inspection for synthetic prompt-injection cases; report only narrow indicators.
- [x] Connect corpus, retrieval, answer generation, and deterministic checks in a Studio RAG flow.
- [ ] Add unified comparison for supported fault scenarios and durable recovery evidence; existing surfaces remain separate.
- [x] Unify discovery in an LLM Engineering Lab while retaining current routes.
- [ ] Verify loopback-provider durable workflow, strict offline replay and unchanged provider request count in a browser; no durable provider workflow was created in this acceptance.
- [x] Verify existing evaluation/comparison/judge and new RAG/injection paths with deterministic fixtures and API/UI tests.
- [x] Run full Python/frontend suites and audit; PostgreSQL-gated Rust tests remain blocked by missing test database URL.
- [x] Run browser acceptance against an isolated deterministic fixture API and the new RAG/prompt-injection pages; persistent port 8766 was left untouched and still predates these routes.
- [x] Document all seven verdicts and fixture-vs-live limitations in `docs/LLM_CAPABILITIES_ACCEPTANCE.md`.
- [ ] Review secrets/diff, commit validated changes, then push after final verification.
