# LLM Engineering Workflows — Task Checklist

- [x] Map all seven use cases to APIs, UI and evidence provenance.
- [x] Add judge injection-boundary, artifact-redaction and disabled-live-gate tests.
- [x] Add bounded Studio execution/inspection for synthetic prompt-injection cases; report only narrow indicators.
- [x] Connect corpus, retrieval, answer generation, and deterministic checks in a Studio RAG flow.
- [ ] Add unified comparison for supported fault scenarios and durable recovery evidence; existing surfaces remain separate.
- [x] Unify discovery in an LLM Engineering Lab while retaining current routes.
- [ ] Verify loopback-provider durable workflow, strict offline replay and unchanged provider request count in a browser; no durable provider workflow was created in this acceptance.
- [x] Verify existing evaluation/comparison/judge and new RAG/injection paths with deterministic fixtures and API/UI tests.
- [x] Run the full Python suite (1,306 passed, 17 skipped, 9 deselected), Ruff, format, and locked dependency audit; database-gated Python E2E separately passed 11 with 1 optional-container skip.
- [x] Run browser acceptance through the persistent Vite/Studio API path for the new RAG/prompt-injection pages and inspect existing workflow evidence; no fresh durable workflow/replay was created.
- [x] Document all seven verdicts and fixture-vs-live limitations in `docs/LLM_ENGINEERING_FULL_ACCEPTANCE.md`; the earlier `docs/LLM_CAPABILITIES_ACCEPTANCE.md` is marked historical.
- [ ] Review secrets/diff, commit validated changes, then push after final verification.

## Follow-up acceptance (2026-11-02)
- [x] Start the current loopback Studio API on 8766 and verify current lab routes in the persistent frontend path without printing secrets.
- [x] Add evidence-bound failure/recovery records view, an explicit unavailable state for aggregate scenario coverage, and an expired-session unlock path. The aggregate failure matrix itself remains incomplete.
- [ ] Execute and inspect a fresh deterministic loopback BYOK workflow, then strict replay with no additional provider fixture request.
- [x] Add bounded metadata-only artifact history; it remains filesystem-backed and does not provide dataset CRUD, export, or PostgreSQL owner scoping.
- [ ] Run complete browser acceptance through the persistent frontend, Studio API, coordinator, Python worker, and isolated development PostgreSQL; the RAG/injection path ran, but fresh durable create/replay and current recovery data display remain unverified until the operator session is unlocked.
- [x] Full Rust workspace regression passed (265 passed, 16 ignored), Rust format/Clippy passed, frontend typecheck/lint/Vitest (298)/production build passed, and Python suite/mypy/audit passed.
- [ ] Review secrets/diff, commit once, and push `main` after final runtime verification.
