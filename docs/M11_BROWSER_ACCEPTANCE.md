# M11 Browser Acceptance

**Status: PARTIAL — earlier authoring controls were observed in a real browser; the executable LLM workflow journey is not available in the current backend contract.**

The Studio graph editor already has React Flow authoring, dependency edges,
validation, import/export and coordinator-backed workflow submission. The
current change adds an explicit mapping control for v1 workflow input and
direct upstream output references.

## Performed browser steps

At `http://127.0.0.1:5173/workflows/new`, the actual Studio rendered the live
handler list and empty React Flow canvas. The list contained eight registered
handlers and did not advertise LLM or RAG nodes. In a new unsaved browser
draft, the test added `json.identity` and `python.agent.delay`, set workflow
input JSON, and used the inspector mapping control to map `question` from
`workflow_input.question`. The node input visibly serialized as the explicit
`$agentrix_ref` v1 object. Validate returned the visible success message
“Workflow is valid against the coordinator contract.” The test did not save a
local draft or submit a run, so there was no database mutation.

A screenshot of the populated unsaved graph and inspector was captured in the
browser session, but no screenshot file or Playwright trace was exported. This
is visual evidence of authoring only; it does not meet M11's execution
acceptance.

Focused frontend checks passed:

```powershell
cd web
npm run typecheck
npm test -- --run src/features/authoring/graph-model.test.ts src/features/authoring/workflow-editor-page.test.tsx
```

Result: TypeScript passed; 2 test files and 35 tests passed. These are frontend
tests and are not counted as browser/backend integration.

The earlier manual browser observation did not save screenshots or a trace.
The typed dataflow migration was subsequently exercised by the PostgreSQL
integration suite against isolated `agentrix_test_m11` (30 tests passed). The
local Studio/coordinator stack was not restarted or pointed at the test
database. The durable worker currently has no LLM handler, owner-bound
credential resolution, or model output evidence contract for this journey.
Deterministic AI, RAG, tool/approval, replay, recovery, and node
execution-inspector journeys remain unimplemented or unverified.

## Current-turn real-stack Playwright check

Command:

```powershell
cd web
npx playwright test e2e/workflow-builder.spec.ts --project local-stack
```

Result: **1 passed**. The browser used the actual local Studio and coordinator,
created one harmless two-step deterministic DAG, verified coordinator
completion and persisted graph state, and opened the trace view. It did not
configure or run an LLM node and therefore does not meet the requested M11
vertical slice. Final retest run ID: `cbe46f32-763a-4fea-a0a8-2aa972d4651c`. Browser launch initially failed twice on the sandboxed Edge
profile; the passing run used a task-local writable `TEMP`/`TMP` directory and
the browser test process was elevated. Screenshots are saved at
`target/local-full-stack-browser-acceptance/playwright/test-results/workflow-builder-visual-wo-14d4d-mits-a-real-coordinator-DAG-local-stack/`.
