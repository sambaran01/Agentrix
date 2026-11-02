# LLM Engineering Workflows — Implementation Plan

## Intent
Make the seven requested LLM engineering workflows discoverable and runnable in existing local-first Agentrix Studio. Reuse managed providers, SDK evaluation/RAG/fault/replay code, Python Studio APIs, and Rust durable-workflow APIs. Do not create another execution engine or enable automatic provider calls.

## Audit baseline
Existing code provides provider adapters and Models & Providers; durable workflow authoring; registered scenario runs; deterministic RAG scoring; explicit groundedness judging; bounded multi-provider comparison; strict local replay; and durable recovery inspection. Gaps are integration and evidence completeness: RAG scoring accepts supplied rankings rather than executing one corpus-to-answer journey; Campaign C UI imports reports rather than executing cases; groundedness uses a fixed rubric; the failure matrix is split across simulation and durable recovery pages; prompt-injection resistance is not established by fixture scoring.

## Follow-up audit (2026-11-02)
The persistent development frontend and Rust coordinator are present, but the Studio API process on 8766 is an older launcher: `/api/v1/health` returns 200 while `/api/v1/evaluations/rag-lab/capabilities` returns 404. A new loopback-only launcher is under focused test. The existing RAG lab, prompt-injection campaign, groundedness judge, and comparison endpoints use bounded local artifacts; this is persistent local evidence, not owner-scoped PostgreSQL evaluation storage. The existing RAG lab uses bounded submitted document content and a temporary local index; it does not yet implement a persisted pgvector document-ingestion product. Existing workflow authoring, BYOK, worker dispatch, replay, and M11 recovery remain coordinator-backed and must be verified separately from Studio lab artifacts.

## Architecture decisions
1. Python remains the SDK/Studio simulation and evaluation executor; Rust/PostgreSQL remain authoritative for durable workflows.
2. Extend existing contracts and artifacts. New routes are additive, strict, bounded, loopback-only, and use registered targets.
3. Keep evidence provenance explicit: fixture, deterministic local execution, or provider observation. Never label fixtures as observed model behavior.
4. Provider calls require the existing server opt-in and explicit user submission. Automated acceptance uses fake providers or the existing loopback fixture.
5. Strict replay remains offline; M4/M11 distributed diagnostics are not M2 recordings.
6. Report token usage/cost only from provider-returned usage and verified pricing.

## Requirements-to-tests matrix
| Use case | Existing capability | Gap closure | Verification |
|---|---|---|---|
| Agent execution | Workflow editor, saved-provider model handler, worker, debugger | Integrate entry points and accurately expose tool/model limits | Loopback workflow, replay counter, invalid/failure cases |
| Model evaluation | Comparison engine and workbench | Clear task modes and provenance; no unsupported scores | Fake-provider Studio API + UI tests |
| LLM judge | Explicit groundedness API/UI | Clarify fixed rubric, test hostile evidence and safe artifacts | Fake judge, malformed response, injection and redaction tests |
| RAG | Corpus/index/retrieval SDK, fault engine, deterministic scoring | Connect existing registered retrieval to a Studio run journey | Deterministic fixtures; no invented semantic quality |
| Prompt injection | Synthetic Campaign C dataset/scorer, report import, retrieval faults | Execute/inspect registered cases; distinguish fixture from model evidence | Deterministic and fake-provider tests; canary checks |
| Cross-provider | Registry-backed bounded comparison | Show model capabilities and unsupported paths without substitution | Fake adapters, failure/timeout/provenance tests |
| Failure/recovery | Scenario fault runs; durable retry/replay/recovery APIs | Compare supported scenarios and recovery evidence in one workflow | Local provider/process recovery; no redispatch/stale commit |

## Ownership
Primary owns contract integration, docs, final acceptance, and Git. Backend agent owns Python Studio API and SDK integration. Frontend agent owns new `web/src/features/llm-lab/**` and navigation. Independent reviewer owns read-only correctness/security review, then isolated regression tests. Avoid shared migration, lockfile, and roadmap edits.

## Phases
1. Confirm trusted registries, route contracts, and local fixtures.
2. Add regression tests for missing execution and security paths.
3. Implement bounded backend orchestration over existing SDK APIs.
4. Implement discoverable Studio navigation and case-level evidence views.
5. Run deterministic, process, and browser acceptance.
6. Run language, frontend, security, and packaging checks.
7. Update acceptance docs and commit verified slices; push after final local validation.

## Follow-up acceptance tasks
1. Replace only the verified stale Studio API process with the tested loopback launcher; verify current provider registration metadata without exposing credentials and keep inference user-triggered.
2. Add a truthful failure/recovery matrix view over existing scenario, workflow, attempt, and recovery evidence; never synthesize missing provider/worker events.
3. Run the existing loopback-provider workflow through the persistent coordinator, then strict offline replay, and verify the fixture request counter does not increase on replay.
4. Close remaining automated gaps that fit the established local artifact model (bounded artifact history, configurable/repeatable judge rubric only if the SDK contract supports it, evaluation export/history); do not add a second workflow database.
5. Exercise the actual browser against persistent services and document each feature as implementation, deterministic verification, or live-provider verification separately.

## Security and acceptance gates
- Reject arbitrary Python, shell, import paths, provider URLs, and worker credentials from browser input.
- Keep provider keys server-side and live calls explicit/off by default.
- Treat attack data as untrusted; deterministic policy checks do not prove model resistance.
- Bound payload/case/target/output sizes, timeouts, and concurrency; report cancellation truthfully.
- Do not call paid providers during automated tests.
- Completion requires real Studio-to-API behavior, regression tests, safe evidence, and honest live-provider limitations.
