# Premium Visual Workflow Builder Implementation Plan

> **For agentic workers:** Native execution in this session; steps use checkboxes for tracking.

**Goal:** Replace the stacked workflow form with a canvas-first Agentrix editor over the existing coordinator DAG contract.

**Architecture:** Use `@xyflow/react` for graph interaction while keeping the coordinator's allowlisted handler registry and `WorkflowCreateRequest` as the only executable workflow contract. Keep graph coordinates and user drafts in browser-local editor state; submit only existing API fields, preserve explicit inputs/dependencies, and explain that the coordinator currently creates immutable runs rather than editable persisted definitions. Do not represent LLM, RAG, approval, or tool execution semantics that the coordinator does not expose.

**Tech Stack:** React 19, TypeScript, Vite, TanStack Query, React Router, Vitest, Testing Library, Playwright, `@xyflow/react`.

**Spec:** User-provided “Agentrix — Premium Visual Agent Workflow Builder” brief (2026-10-31).

## Global Constraints

- Preserve the first-50 handler allowlist, 256-node limit, 1 MiB input limit, JSON depth limit 64, and durable coordinator contract.
- Visual edges compile to `depends_on`; do not imply output propagation.
- Keep unsupported model/tool/agent nodes unavailable; never fabricate execution evidence.
- No backend API changes, provider inference calls, commits, pushes, deployments, or hosted CI.
- Existing uncommitted work is user work; do not revert it.

## Review Focus

- Dropped nodes after viewport pan/zoom must retain graph coordinates.
- Dependency edge reconnection and insertion must reject cycles and dangling IDs.
- Existing imports without `depends_on` must retain legacy ordinal-chain semantics.
- Invalid JSON or retry policy must remain in the draft and never reach the coordinator.
- Local editor metadata must not leak into workflow execution input or API serialization.

### Task 1: Graph contract and canvas state

**Files:** `web/src/features/authoring/graph-model.ts`, `graph-model.test.ts`.

- [ ] Add graph-position, validation-error, and pure canvas edit helpers with tests for duplicate ID, 256-node ceiling, coordinate serialization, valid edges, and cycle rejection.
- [ ] Preserve current `loadWorkflowGraph`, dependency helpers, and serialization behavior for legacy and DAG definitions.

### Task 2: Canvas-first authoring workspace

**Files:** `web/src/features/authoring/workflow-editor-page.tsx`, new focused authoring components as needed, `workflow-graph.css`, `workflow-editor-page.test.tsx`, `web/package.json`, `web/package-lock.json`.

- [ ] Add `@xyflow/react` and replace the SVG/stacked layout with a full-height canvas, compact toolbar, searchable allowlist palette, inspector, minimap, zoom/fit, selection, and contextual add flow.
- [ ] Support pointer drag/drop, drag-to-connect/reconnect, pan/zoom, node move, multi-select, duplicate, delete, undo/redo, and keyboard add/configure/delete/nudge.
- [ ] Keep only coordinator-allowlisted handlers executable; label fixed JSON inputs and lack of output propagation.
- [ ] Add per-node validation errors and concise summary; retain advanced JSON import/export and current bounds.
- [ ] Save non-secret drafts/layout locally and submit only the existing API request schema.

### Task 3: Coordinator execution handoff and browser acceptance

**Files:** authoring components/tests, `web/e2e/workflow-editor.spec.ts` (or existing E2E suite location), acceptance evidence.

- [ ] Verify actual handler registry, workflow creation, persisted API state, and navigation with existing backend APIs; do not claim unsupported editable save/load or LLM execution.
- [ ] Add Playwright coverage for add, connect, reconnect/cycle rejection, drag, config, validation, save/restore, and coordinator submission.
- [ ] Run focused Vitest, typecheck, lint, build, Playwright against local stack, and inspect screenshots at desktop and mobile widths.

## Acceptance Evidence

- Focused tests prove graph-to-API compilation omits editor-only positions and preserves handler IDs, JSON inputs, retries, and dependencies.
- Real-browser execution confirms the coordinator receives the existing request schema and returns a real workflow ID.
- Report unsupported editable definitions, LLM nodes, output mappings, trace/replay links, and backend run-state subscription as unavailable when the current backend contract does not provide them.
