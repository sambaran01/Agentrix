# M5.2 Developer Studio Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Each task has a focused implementation owner; primary integration owns shared API contracts and documentation.

**Goal:** Deliver the roadmap-defined M5.2 workflow DAG authoring, M2 replay comparison inspection, and accurate persisted per-workflow metric evidence in the existing local console.

**Architecture:** Add same-workflow dependency edges to the durable Rust workflow model and scheduler while retaining serial dispatch, then expose authoring through a new React feature. Persist value-free M2 regression artifacts through the existing Python SDK/CLI and let the console import and inspect those files without executing Python from the browser. Reuse the current PostgreSQL-derived metrics API; do not add a second database or unsupported cost estimate.

**Tech Stack:** Rust stable, Tokio, Axum, SQLx/PostgreSQL; Python 3.12, Pydantic v2, Typer, pytest, uv; React, TypeScript, Vite, TanStack Query, Vitest.

**Spec:** `docs/superpowers/specs/2026-10-25-m52-studio-design.md`

## Global Constraints

- PostgreSQL remains the authority for durable workflows and their evidence.
- M2 recordings and regression results remain local SDK artifacts, separate from durable PostgreSQL workflow event/trace evidence.
- No parallel step execution in this milestone. A DAG determines readiness and a stable topological order, while the coordinator retains its existing limit of one active step per workflow.
- No step output interpolation, conditional branches, checkpoints, or distributed replay of durable workflows.
- No cost estimates. PostgreSQL does not persist model token usage or a versioned provider/model pricing source; duration is not a valid cost proxy.
- Keep the coordinator and any local artifact bridge bound to loopback.
- Do not modify Chroma vulnerability status or add audit exceptions.
- Do not publish or start M5.3. Commit and push require explicit user authorization, which was provided after implementation.
- Execute implementation tasks serially in the current workspace so the uncommitted M5.1 acceptance state remains available; do not create a clean worktree that omits it.

## Review Focus

- Dependency field presence: all omitted preserves the old chain, all present enables graph mode (including empty root lists), and mixed presence is rejected.
- Invalid topology: duplicate/missing/self/cross-workflow edges and cycles are rejected before any workflow rows/events persist.
- Readiness: a node cannot be claimed before every dependency completes; stable ordinal tie-breaking and one active step per workflow remain enforced.
- Legacy compatibility: migrated and newly submitted legacy workflows retain ordinal predecessor-chain behavior.
- Replay artifact import: unsupported versions, malformed JSON, oversized files, and unavailable evidence render safely and never become MATCH by default.

---

### Task 1: Add a typed DAG validator in `agentrix-core`

**Files:**
- Create: `crates/agentrix-core/src/workflow_graph.rs`
- Modify: `crates/agentrix-core/src/lib.rs`
- Test: unit tests in `crates/agentrix-core/src/workflow_graph.rs`

**Interfaces:**
- Produces `validate_dependency_graph(nodes: &[(StepId, Vec<StepId>)]) -> Result<(), WorkflowGraphError>`.
- `WorkflowGraphError` distinguishes duplicate node, missing dependency, self-dependency, duplicate edge, and cycle without including input JSON values.

- [ ] **Step 1: Write failing unit tests** for a valid chain, a valid multi-root DAG, duplicate node IDs, missing/self/duplicate edges, and a cycle.
- [ ] **Step 2: Run** `cargo test --locked -p agentrix-core workflow_graph`; confirm the new validator tests fail because the API is absent.
- [ ] **Step 3: Implement the typed graph validator** with an O(V+E) topological check and no new dependencies.
- [ ] **Step 4: Run** `cargo test --locked -p agentrix-core workflow_graph`; all graph validator tests pass.

### Task 2: Persist dependencies and backfill legacy chains

**Files:**
- Create: `crates/agentrix-coordinator/migrations/0009_workflow_step_dependencies.sql`
- Modify: `crates/agentrix-coordinator/src/persistence/models.rs`
- Modify: `crates/agentrix-coordinator/src/persistence/repository.rs`
- Test: `crates/agentrix-coordinator/tests/postgres_integration.rs`

**Interfaces:**
- Add a `WorkflowGraphCreate` repository input containing the existing `WorkflowCreate` plus validated step dependency pairs; retain `create_workflow(WorkflowCreate)` as a legacy-chain wrapper so existing callers and fixtures need not change.
- Add a bounded `WorkflowGraphRecord` read model containing step ID, name, ordinal, and dependency IDs only.
- Add repository methods `create_workflow_graph(...)` and `get_workflow_graph(RunId)`.

- [ ] **Step 1: Write failing PostgreSQL integration tests** for migration backfill, same-workflow foreign keys, explicit roots/edges, and graph read ordering.
- [ ] **Step 2: Run** `cargo test --locked -p agentrix-coordinator --test postgres_integration workflow_graph` with the existing disposable `AGENTRIX_TEST_DATABASE_URL`; confirm the new cases fail against the current schema.
- [ ] **Step 3: Add migration 0009** with a workflow-scoped dependency table, bounded indexes/constraints, and backfill of existing steps into ordinal predecessor chains.
- [ ] **Step 4: Implement transactional create/read repository methods**; keep existing `create_workflow` behavior by building the ordinal chain.
- [ ] **Step 5: Run the focused PostgreSQL integration tests** against the repository's disposable pgvector setup; verify existing workflows retain their old ordering.

### Task 3: Validate graph creation and expose safe graph reads

**Files:**
- Modify: `crates/agentrix-coordinator/src/app.rs`
- Modify: `crates/agentrix-coordinator/src/persistence/repository.rs`
- Test: `crates/agentrix-coordinator/tests/http_contract.rs`
- Test: `crates/agentrix-coordinator/tests/postgres_integration.rs`

**Interfaces:**
- Extend `CreateStepRequest` with `id: Option<StepId>` and `depends_on: Option<Vec<StepId>>` presence semantics.
- If all `depends_on` fields are absent, create the legacy ordinal chain. If all are present, require explicit step IDs and validate the DAG. Reject partial presence.
- Add `GET /v1/workflows/{id}/graph`, returning `workflow_id`, `nodes[{step_id,name,ordinal,depends_on}]`, and no step input/output payloads.
- Add `GET /v1/workflow-handlers?limit=50&offset=0`, returning only handler IDs in the bounded safe allowlist projection for the current coordinator mode; cap pages at 100.

- [ ] **Step 1: Write failing HTTP/PostgreSQL tests** for legacy omission, explicit empty roots, mixed field presence, invalid/cyclic graphs, unknown handlers, safe handler listing, and graph read isolation.
- [ ] **Step 2: Run** focused `http_contract` and PostgreSQL graph tests; confirm the new route/validation tests fail.
- [ ] **Step 3: Implement request-presence handling and pre-persistence validation**; no invalid graph may create a workflow or event.
- [ ] **Step 4: Add the graph and handler projection routes** with the existing loopback API/body-size boundary and generic error envelope.
- [ ] **Step 5: Run focused API tests** and verify graph reads never expose workflow inputs or step outputs.

### Task 4: Gate claims on DAG prerequisites without parallelizing a workflow

**Files:**
- Modify: `crates/agentrix-coordinator/src/persistence/repository.rs`
- Test: `crates/agentrix-coordinator/tests/execution_integration.rs`
- Test: `crates/agentrix-coordinator/tests/remote_execution_integration.rs`

- [ ] **Step 1: Write failing execution tests** for a two-root join, a blocked child, deterministic ordinal tie-breaking, retry of a prerequisite, and the one-active-step-per-workflow invariant.
- [ ] **Step 2: Run** the focused database-backed execution tests and confirm current ordinal gating cannot represent the specified graph.
- [ ] **Step 3: Replace lower-ordinal readiness with dependency completion checks** while retaining the active-step exclusion, lease fencing, retry recovery, and fail-fast cancellation behavior.
- [ ] **Step 4: Run** focused local/remote execution tests and existing worker-process acceptance; ensure legacy chains still execute in the original order.

### Task 5: Carry graph definitions through the Python durable client

**Files:**
- Modify: `packages/python-sdk/src/agentrix/durable/models.py`
- Modify: `packages/python-sdk/src/agentrix/durable/client.py`
- Test: `tests/test_durable_client.py`

- [ ] **Step 1: Write failing client tests** for omitted legacy dependencies, explicit roots/edges, partial dependency presence rejection, and round-trip graph reads.
- [ ] **Step 2: Run** `uv run pytest tests/test_durable_client.py -q`; confirm missing graph fields/routes fail validation.
- [ ] **Step 3: Add strict dependency fields and graph response models**; serialize unset dependencies as omitted and explicit empty lists as present.
- [ ] **Step 4: Add `get_workflow_graph` to the durable client** with the existing UUID/path and response validation rules.
- [ ] **Step 5: Run** the focused durable client tests and Ruff/mypy for touched Python sources.

### Task 6: Add tested graph model and API types to the console

**Files:**
- Create: `web/src/features/authoring/graph-model.ts`
- Create: `web/src/features/authoring/graph-model.test.ts`
- Modify: `web/src/lib/api.ts`
- Modify: `web/src/lib/types.ts`

- [ ] **Step 1: Write failing UI-model tests** for stable node order, add/remove dependency, self/cycle rejection, explicit root serialization, and legacy graph loading.
- [ ] **Step 2: Run** `npm test -- --run src/features/authoring/graph-model.test.ts`; confirm the model tests fail because the model/API is absent.
- [ ] **Step 3: Implement pure graph editing/validation helpers** and typed `createWorkflow`, `getWorkflowGraph`, and `listWorkflowHandlers` API calls using the existing same-origin client.
- [ ] **Step 4: Run** the focused Vitest file and TypeScript typecheck.

### Task 7: Build the workflow authoring screen

**Files:**
- Create: `web/src/features/authoring/workflow-editor-page.tsx`
- Create: `web/src/features/authoring/workflow-graph.css`
- Create: `web/src/features/authoring/workflow-editor-page.test.tsx`
- Create: `web/src/features/authoring/routes.tsx`

- [ ] **Step 1: Write failing component tests** for loading/error/empty handler lists, keyboard-accessible edge editing, cycle feedback, bounded JSON input, submit rejection, successful submit navigation, and clear “one active step per workflow” semantics.
- [ ] **Step 2: Run** the focused Vitest files and confirm the authoring route and interactions are absent.
- [ ] **Step 3: Implement the authoring page** with accessible add/remove controls, equivalent ordered list controls, handler allowlist choices, retry-policy fields, dependency visualization, and a single create-workflow submission.
- [ ] **Step 4: Run** the focused component tests, frontend lint, and TypeScript typecheck.

### Task 8: Register authoring routes and navigation

**Files:**
- Modify: `web/src/features/workflows/workflow-detail-page.tsx`
- Test: `web/src/features/workflows/workflow-detail-page.test.tsx`

- [ ] **Step 1: Write failing tests** for persisted dependency edges, step status attribution, and an explicit no-graph/unavailable state.
- [ ] **Step 2: Run** the focused workflow detail tests and confirm graph evidence is not displayed.
- [ ] **Step 3: Add an execution-graph panel** using `/graph` edges and authoritative existing step statuses; do not merge this view with the timeline or trace.
- [ ] **Step 4: Run** focused workflow detail tests and full frontend tests/typecheck.

### Task 9: Add versioned local regression artifacts to the Python CLI

**Files:**
- Create: `packages/python-sdk/src/agentrix/regression/artifacts.py`
- Modify: `packages/python-sdk/src/agentrix/regression/__init__.py`
- Modify: `packages/python-sdk/src/agentrix/cli.py`
- Test: `tests/test_regression_artifacts.py`
- Test: `tests/test_cli_regression.py`

**Interfaces:**
- Add `RegressionArtifact` with `regression_schema_version: Literal[1]`, canonical artifact UUID, and one typed `RegressionResult`.
- Add bounded atomic `write_regression_artifact(result, directory=Path('.agentrix/regressions')) -> Path` with a 1 MiB serialized limit and the existing artifact symlink/path checks. Derive the artifact UUID from the typed result's canonical `regression_id`.
- Add `agentrix regress --save-artifact`; preserve current stdout JSON format and default CLI behavior.

- [ ] **Step 1: Write failing tests** for saved MATCH/REGRESSION/UNAVAILABLE outcomes, canonical UUID validation, symlink paths, size bound, and unchanged default CLI JSON.
- [ ] **Step 2: Run** the focused regression/CLI tests and confirm the writer/option is absent.
- [ ] **Step 3: Implement the versioned artifact envelope and atomic writer** using existing artifact utilities; persist only the typed value-free result.
- [ ] **Step 4: Add the opt-in CLI flag** with fixed default storage root and no user-supplied path or executable input.
- [ ] **Step 5: Run** `uv run pytest tests/test_cli_regression.py tests/test_regression_artifacts.py -q` and Python lint/type checks.

### Task 10: Add the replay artifact validator

**Files:**
- Create: `web/src/features/replays/regression-artifact.ts`
- Create: `web/src/features/replays/regression-artifact.test.ts`

- [ ] **Step 1: Write failing parser tests** for schema version 1, malformed/oversized content, unknown fields, all comparison statuses, value-free differences, and unavailable assertions/final state.
- [ ] **Step 2: Run** `npm test -- --run src/features/replays/regression-artifact.test.ts`; confirm the parser is absent.
- [ ] **Step 3: Implement strict parsing** for the versioned artifact envelope and typed value-free `RegressionResult` fields.
- [ ] **Step 4: Run** the focused parser tests and frontend typecheck.

### Task 11: Build the replay comparison import page

**Files:**
- Create: `web/src/features/replays/replay-comparison-page.tsx`
- Create: `web/src/features/replays/replay-comparison-page.test.tsx`
- Create: `web/src/features/replays/replays.css`
- Create: `web/src/features/replays/routes.tsx`

- [ ] **Step 1: Write failing component tests** for file selection, loading/invalid/empty states, all comparison statuses, value-free differences, and unavailable assertions/final state.
- [ ] **Step 2: Run** the focused Vitest files and confirm the parser and screen are absent.
- [ ] **Step 3: Implement strict bounded import** of a locally selected `RegressionArtifact` JSON file (maximum 1 MiB); render messages as escaped text and never persist report content in browser storage.
- [ ] **Step 4: Implement comparison evidence details** including source recording/run, replay ID, evidence provenance, differences, diagnostics, and explicit replay limitations; do not expose raw prompt/tool/model data or imply network isolation.
- [ ] **Step 5: Run** focused page tests and full frontend typecheck/lint/tests/build.

### Task 12: Register both M5.2 console routes

**Files:**
- Modify: `web/src/app/route-modules.ts`
- Test: `web/src/app/console-app.test.tsx`

- [ ] **Step 1: Add failing route inventory assertions** for the authoring and replay-comparison routes/navigation.
- [ ] **Step 2: Run** `npm test -- --run src/app/console-app.test.tsx`; confirm both routes are absent.
- [ ] **Step 3: Register both feature modules** centrally while keeping the M5.1 route inventory intact.
- [ ] **Step 4: Run** the route inventory test and the complete frontend typecheck/lint/test/build suite.

### Task 13: Document DAG and replay contracts

**Files:**
- Modify: `ARCHITECTURE.md`
- Modify: `docs/API_DESIGN.md`
- Modify: `docs/EXECUTION_MODEL.md`
- Modify: `docs/SECURITY.md`
- Modify: `docs/DECISIONS.md`

- [ ] **Step 1: Document** the optional graph dependency request contract, presence compatibility, same-workflow validation, migration backfill, serial readiness semantics, and immutable submitted runs.
- [ ] **Step 2: Document** local regression artifact storage/import, field exposure, strict replay limitations, and the fact that browser artifact import does not execute agent code.
- [ ] **Step 3: Document** loopback/local-user trust assumptions and explicitly retain “trusted plugins are not sandboxes.”
- [ ] **Step 4: Review** the docs against API schemas and persisted behavior; run `git diff --check`.

### Task 14: Verify persisted metrics and publish M5.2 acceptance evidence

**Files:**
- Modify: `README.md`
- Modify: `docs/M5_CONTROL_PLANE_ACCEPTANCE.md`
- Modify: `docs/TESTING_STRATEGY.md`
- Create: `docs/M5_STUDIO_ACCEPTANCE.md`
- Modify: `ROADMAP.md` only after all verified gates pass

- [ ] **Step 1: Re-run metric evidence tests** proving per-workflow values derive from persisted attempts/spans and queue-wait/result-submission fields remain null; verify no cost estimate is displayed.
- [ ] **Step 2: Run the M5.2 graph-process/browser acceptance** using disposable PostgreSQL/pgvector and existing real-process launch conventions. Verify graph creation, dependency readiness, graph inspection, and existing timeline/trace behavior.
- [ ] **Step 3: Exercise the regression artifact flow** with real Python SDK `agentrix regress --save-artifact` results, then import and inspect them in the browser; include a mismatch and unavailable-evidence case.
- [ ] **Step 4: Run full regression**: Rust fmt/clippy/tests/release build; Python sync/Ruff/format/mypy/pytest/audit; frontend typecheck/lint/tests/build; `git diff --check`.
- [ ] **Step 5: Write the acceptance report** with exact test counts, artifact paths, Chroma advisory status, hosted CI status, release-security status, and limitations. Mark M5.2 accepted in `ROADMAP.md` only if every technical gate passes.

## Checkpoints

### Checkpoint A: Backend contract
- [ ] Migration/backfill passes on disposable PostgreSQL.
- [ ] Graph validation and readiness tests pass.
- [ ] Legacy serial workflow tests and process acceptance pass.

### Checkpoint B: Console features
- [ ] Graph authoring and inspection work against real coordinator/PostgreSQL data.
- [ ] M2 regression artifact import shows real SDK evidence and unavailable fields truthfully.
- [ ] M5.1 routes, timeline, traces, and metrics remain unchanged and pass browser regression.

### Checkpoint C: Milestone review
- [ ] All locked Rust/Python/frontend regressions pass with exact counts recorded.
- [ ] Cost, queue-wait, result-submission latency, hosted CI, Chroma advisories, and production readiness remain accurately classified.
- [ ] Final whole-change review is clean; commit and push only under the later explicit user instruction.

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Dependency compatibility changes old workflow ordering | Previously submitted work could become claimable in a different order | Backfill every existing workflow as an ordinal predecessor chain; preserve the legacy repository API wrapper. |
| Browser DAG could imply parallel execution or output dataflow | Developers could rely on unsupported behavior | State serial dispatch and fixed per-step inputs in the UI; add acceptance assertions for one active step per workflow. |
| Regression JSON may include unsafe or sensitive content | Browser could reveal local artifact data | Persist a typed value-free `RegressionResult` only, cap artifacts at 1 MiB, reject malformed versions, render as text, and do not store imported payloads in browser storage. |
| Workflow metrics may be mistaken for cost/global rate | Unsupported operational claims | Keep current per-workflow aggregation scope; display unavailable queue/result fields; leave cost estimates unavailable. |
