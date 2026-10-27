# M8 — Live Integration, End-to-End Verification & Release Hardening

**Status:** In progress. This milestone was reconciled against `ROADMAP.md` on 2026-10-27; no M8 definition existed. M7 remains authorized and in progress, with its existing scope and semantics unchanged.

## Objective

Turn the existing AI-capabilities implementation into a reproducible, evidence-backed local release-candidate baseline. This is verification, integration, optimization, and hardening; do not expand the product beyond fixes required to meet the approved acceptance criteria.

## Workspace ruling

The checkout already contains the user's in-progress AI initiative implementation and substantial uncommitted changes. A clean worktree would omit that implementation and a reset could destroy it. Continue in the current checkout, inspect and preserve user changes, and do not reset, clean, commit, push, deploy, or touch M7 policy/approval sources or migrations.

## Audited baseline and environmental gates

- Git revision: `7b977b3d55b6dcb71b0734ff857e08877b52f950`; extensive pre-existing user changes are present.
- M8 did not exist in the roadmap; the new section records it in progress only.
- Existing Python provider, embedding, RAG, metrics, judge, comparison, Simulation Lab, debugger, replay and provider-management code is present. M8 must test and harden it rather than rebuild it.
- Fresh environment probes found no `OPENAI_API_KEY`, no Ollama executable, and no installed OpenAI, Qdrant, pgvector, Chroma, or LangGraph/OpenTelemetry optional clients. No model downloads or paid calls are allowed by current authorization.
- A read-only Docker inventory identified `agentrix-m7-preview-1e5a2878` and `agentrix-local-redis`, both unrelated existing services. They are off-limits. Repository scripts already create uniquely named, loopback-bound disposable acceptance containers and ownership-check before cleanup; only those task-owned containers may be started or removed.
- The Qdrant example defaults to an in-memory client and deterministic fake embeddings; its current evidence is fixture-only, not live semantic RAG. Chroma is not an acceptable fallback while advisories remain unresolved.

## Parallel ownership

Work in the shared checkout with explicit disjoint paths and no overlapping edits:

- A — provider acceptance: managed OpenAI/Ollama chat adapters and provider contract tests/docs; do not edit embedding, RAG or UI files.
- B — RAG/evaluation acceptance: embedding adapters, vector adapters, RAG/evaluation/comparison SDK code, RAG tests/examples/docs; do not edit managed chat or UI.
- C — infrastructure acceptance: disposable service and real-process harness scripts/tests, Rust/worker acceptance only if a verified defect requires a change; do not change M7 sources/migrations.
- D — frontend acceptance: `web/` only.
- E — CI/packaging: `.github/workflows/`, package/test-profile configuration and quickstart/release docs only; coordinate any Python dependency changes with B.
- F — independent security/evidence review: read-only review initially; report findings without edits unless a specific corrective change is separately assigned.

The root agent owns phase coordination, plan/roadmap/acceptance report, integrated tests, local infrastructure lifecycle, final diff and cross-workstream regressions.

## Sequential phases and exit evidence

1. **Baseline and contract audit:** record current revision/dirty state; inspect provider/RAG/evaluation/UI/API/infra/CI contracts; run fresh baseline build/tests; record available binaries, dependencies and services. Exit: plan, ownership, and truthful pass/fail/blocked baseline established.
2. **Provider and embedding acceptance:** rerun mocked OpenAI/Ollama chat and embedding contracts; verify invalid models, timeout/cancellation, malformed responses, metadata/usage and recording/replay. Run Ollama only if an installed service/model is already available. OpenAI live smoke remains gated behind key presence and explicit spend approval. Exit: contract tests pass; live evidence is real or explicitly blocked.
3. **Real vector/RAG and comparison acceptance:** use disposable pgvector or Qdrant only when dependencies/services are available; run a labeled dataset and record retrieval metrics/latencies, citation/source provenance, answer-generation and evaluator evidence. Exercise repeated same-dataset model comparison and export with deterministic providers; never label those results real model quality. Exit: measured live results or clear blocked evidence plus fixture regression results.
4. **Fault/simulation/debugger end-to-end:** run the fault matrix, baseline/injected/replay regression scenarios, and real coordinator + worker + disposable PostgreSQL process tests. Run browser acceptance against real persisted non-policy workflow data where infrastructure permits; inspect refresh/reconnect, trace/attempt evidence and safe redaction. Exit: end-to-end evidence or explicit exact infrastructure blocker.
5. **Frontend, CI, packaging and performance:** run frontend tests/typecheck/lint/build, Python core/all feasible optional profiles/Ruff/mypy/CLI/wheel checks, Rust fmt/clippy/test/build and process tests; recover environmental failures where feasible without dependency/security suppression. Measure production bundle baseline and after only if a targeted split is justified. Exit: commands and outcomes recorded; no false hosted-CI claim.
6. **Security, integration review and release candidate report:** independently inspect credentials/redaction/endpoints/trust, M7 diff boundaries, Chroma advisories and dependency gates; rerun all changed-surface checks, `git diff --check`, document exact commands/topology/measurements/findings/limitations/deferred work in `docs/M8_LIVE_INTEGRATION_ACCEPTANCE.md`. Exit: all mandatory local evidence passed or each blocked item is explicitly classified with evidence; update roadmap status only to the verified result.

## Global safety and acceptance rules

- No OpenAI live call without key presence, a proposed bounded test and explicit approval; never echo the key. No large model downloads.
- Docker services must be task-owned unique names, isolated test databases, loopback-only published ports, health-checked, and deterministically removed by their ownership-safe runner. Never manipulate the existing M7 preview/shared Redis or unrelated containers.
- No M7 policy/approval semantics, source, migrations, or acceptance changes; no AWS/Terraform deployment; no commit or push.
- Distinguish live, fixture, mocked, simulated, skipped, failed, unavailable, and blocked results. No Chroma advisory suppression.
- Do not claim initiative completion or release readiness until every required local deliverable has passed or been explicitly classified blocked with evidence.
