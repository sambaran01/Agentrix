# Visual builder and provider UI acceptance

Status: **PARTIAL PASS — deterministic workflow authoring/execution, provider metadata verification, encrypted saved-key metadata verification, and focused browser/regression checks are evidenced; durable BYOK inference and LLM/data-flow authoring remain blocked by backend capability gaps.**

## Revision and scope

- Tested source revision: `7ac2a9588674e21ddc80c6fdb33f9774dd6d93b5` (changes in this report are uncommitted).
- Existing M7 authorization and PostgreSQL durable execution architecture were retained.
- No live GroqCloud inference, AWS, or other paid inference request was made. Two authenticated Groq `/models` metadata reads were made with the configured key; they generate no model completion.
- Existing Campaign C and M10 benchmark artifacts were preserved.

## Implemented surfaces

### Models & Providers

The page presents a compact provider header, provider cards, a primary Add Provider action, a refresh action, and collapsible advanced diagnostics retaining prior environment-configured provider details. The credential manager offers provider selection for Groq, OpenAI, Anthropic, Gemini, and OpenRouter; a model datalist plus manual identifier; transient password input and show/hide; add/update/delete; metadata refresh; and an explicit M7-backed local operator unlock/lock session. Saved-Groq Test connection uses the encrypted credential route; the other saved providers explicitly report metadata verification as unsupported. The environment-configured provider card has a separate metadata check. Status is backend metadata, not guessed from key presence.

### Workflow authoring

The primary editor now provides a visual palette and SVG DAG preview, node selection/configuration, dependency selection, validation, save/create, and the existing advanced JSON import/export path. Nodes come from the coordinator's registered executable handler allowlist, rather than a UI-only list. The graph compiles to the existing durable workflow API; it is not a browser-side executor. This is a basic graph authoring slice, not a full n8n/React Flow implementation: pointer-drawn edge creation, pan/zoom/minimap, undo/redo, persisted freeform positions, and all-node typed I/O mappings are not implemented.

## End-to-end evidence

Using the actual Edge Studio tab at `http://127.0.0.1:5173`, a workflow named `Visual builder acceptance - 20261031-01` was created with the palette nodes `json.identity` and `python.agent.echo`, configured with a dependency, validated, submitted to the actual coordinator, and opened at `/workflows/378bcc7d-dcce-4ff2-83b6-50eac6463660`. The workflow detail reached `COMPLETED`; persisted graph state displayed both steps as `COMPLETED`, with two attempts and zero retries. Reported completion duration was 1.17 seconds. This is one real deterministic local integration journey, not a performance distribution. The run reported diagnostic capture unavailable/no diagnostic spans, so it does not establish populated span tracing or replay.

For the provider path, real Edge Playwright clicked the environment-configured Groq metadata check and received browser HTTP 200 plus upstream `GET https://api.groq.com/openai/v1/models` HTTP 200; the result was `model_available` for `openai/gpt-oss-120b`. A second real browser journey unlocked using a freshly provisioned operator credential in an isolated database, saved the configured Groq key through the encrypted vault, and verified that saved credential through the same metadata endpoint. The UI showed `Authenticated · model available`, while the PostgreSQL row showed ciphertext present and `last_verified_at` set. Both journeys made metadata reads only; no generation endpoint was called. Screenshot: `target/local-full-stack-browser-acceptance/playwright/test-results/local-stack-provider-regis-ae75b--without-invoking-inference-local-stack/groq-metadata-verified.png`.

The earlier browser-control attempt timed out and an earlier Playwright attempt hit a sandbox profile-write failure. Re-running with local browser permissions allowed real Edge tests to execute. The final provider metadata check and saved-BYOK metadata journey both passed. Failure artifacts from the earlier runs remain under `target/local-full-stack-browser-acceptance/playwright/test-results/`; they document the setup failures and are not represented as application failures.

## Regression checks

The change-focused Vitest run covered `providers-page.test.tsx`, `provider-credentials-api.test.ts`, and `workflow-editor-page.test.tsx`: **3 files, 52 tests passed**. TypeScript checks and targeted ESLint passed. Full suite, production build, browser E2E, and Rust checks are recorded below after final verification.

| Area | Status | Evidence / limitation |
|---|---|---|
| Provider page redesign and credential form | Implemented, frontend- and browser-tested | Separate M7 unlock dialog/session; real saved-key metadata verification passed. |
| Credential encryption and M7-scoped API | Implemented, unit- and browser/database-tested | Real saved row contained ciphertext and successful metadata status; standalone integration test binary was blocked by an in-use coordinator executable. |
| Saved credential metadata verification | Verified local integration | Rust coordinator decrypted the owner-scoped Groq key and authenticated to `/models`; model availability persisted and appeared in Studio. |
| Saved credential provider invocation | Blocked | No durable LLM workflow handler/provider execution contract. |
| Model/provider capabilities per workflow node | Blocked | Current coordinator workflow handlers do not expose an LLM node configuration contract. |
| Visual deterministic handler graph and durable execution | Verified local integration | One actual Studio-to-coordinator-to-persisted-state workflow completed. |
| Typed automatic node output references | Not implemented | Existing runtime says step outputs are not passed automatically; graph does not invent that runtime behavior. |
| Pointer graph interactions, undo/redo, minimap, live graph node status | Not implemented | Editor is an SVG DAG representation over existing step definitions. |
| Strict replay of the acceptance workflow | Not tested | Workflow produced no diagnostic spans and no recording artifact was created. |
| Live LLM use | Not run | No paid inference authorized. |
| Benchmarking current revision | Partial / blocked | Historical M10B and Campaign C results retained; new measurements are not fabricated. See `docs/AGENTRIX_FULL_STACK_BENCHMARKS.md`. |

## Final verification ledger

| Check | Result |
|---|---|
| Focused provider Vitest | PASS — 2 files, 34 tests |
| Full frontend Vitest | PASS — 33 files, 263 tests |
| TypeScript typecheck | PASS |
| ESLint (`npm run lint`) | PASS |
| Production frontend build | PASS — `npm run build` |
| Playwright Groq metadata E2E | PASS — real Edge; browser request HTTP 200, upstream `/models` HTTP 200; screenshot captured |
| Playwright saved-key BYOK E2E | PASS — real Edge; M7 session, encrypted PostgreSQL save, authenticated model metadata verification; no inference |
| Rust coordinator library tests | PASS — `cargo test --locked -p agentrix-coordinator --lib`, 48/48 |
| Rust coordinator Clippy | PASS — `cargo clippy --locked -p agentrix-coordinator --all-targets -- -D warnings` |
| Rust formatting | PASS — `cargo fmt --all -- --check` |
| PostgreSQL integration test compilation | PASS — `cargo check -p agentrix-coordinator --test postgres_integration` |
| PostgreSQL integration execution | PARTIAL — actual browser write/verify and SQL metadata query passed in an isolated DB; standalone `cargo test --test postgres_integration ...` blocked because the running debug coordinator executable could not be replaced |
| Service restart for new credential routes | PASS — isolated coordinator on 8081 and Vite on 5174 used additive migrations; existing coordinator/workers were left running |
| Full browser E2E suite | NOT RUN — focused provider E2E cases ran; broad application suite was outside this focused acceptance |

## Known product blockers

The goal of choosing an API key in Studio and invoking it through an LLM workflow is not complete. The coordinator now decrypts saved Groq credentials for metadata verification, but no durable inference path reads them. The current durable workflow protocol executes registered deterministic handlers; it has no typed input/output reference resolver, LLM node capability schema, or execution-time node-level model selection. The editor therefore limits authoring to handlers reported by the coordinator and preserves JSON editing. It must not present a successful BYOK workflow execution claim until those backend contracts and integration tests exist.

The local coordinator identity is the existing M7 local operator token, not multi-tenant authentication. Studio's localhost HTTP development transport is not TLS. These limitations are detailed in `docs/AGENTRIX_CREDENTIAL_SECURITY.md`.

## Reproduction commands and artifacts

From `web/`, focused tests: `npm run test -- --run src/features/providers/providers-page.test.tsx src/lib/provider-credentials-api.test.ts src/features/authoring/workflow-editor-page.test.tsx`; full frontend tests: `npm run test -- --run` (latest run: 33 files, 268 tests); lint: `npm run lint`; typecheck: `npm run typecheck`; production bundle: `npm run build`; focused browser journey: `npm run test:e2e -- --grep 'visual workflow canvas'`; visual node render sample: `npm run test:e2e -- --grep '@benchmark'`. The focused browser test now passes in headless Edge with isolated profile permission. Detailed artifacts are under `target/local-full-stack-browser-acceptance/playwright/test-results/`.

Rust checks from the repository root: `cargo fmt --all -- --check`, `cargo clippy --locked -p agentrix-coordinator --all-targets -- -D warnings`, `cargo test --locked -p agentrix-coordinator --lib`. The isolated provider database was used by the browser journey. The standalone integration test should be rerun from a target directory not locked by the manual-inspection coordinator.

## Visual canvas implementation update — 2026-10-31

The later canvas implementation supersedes the earlier “SVG DAG preview” and “pointer graph interactions not implemented” statements above. The authoring route now uses `@xyflow/react` 12.8.5 with a full-height canvas, registered-handler palette, node inspector, draggable nodes, directed dependency edges, edge connection/reconnection, validation, cycle prevention, minimap, pan/zoom controls, multi-selection, duplicate/delete, keyboard shortcuts, import/export, and browser-local saved positions. Graph positions are stripped before submission; the existing coordinator's allowlisted handler and immutable-run contracts remain authoritative.

### Real-browser workflow journey

`web/e2e/workflow-builder.spec.ts` ran in real Microsoft Edge against `http://127.0.0.1:5173` and the live local coordinator API. The test read the coordinator allowlist, created a draft with `json.identity`, dragged a second registered handler to the canvas, configured explicit JSON input, connected it by dragging the actual source handle to the target handle, rejected a reverse cycle, saved and reloaded the draft, checked stable node positions and dependency edges, validated it, and submitted `POST /api/v1/workflows`. Studio showed the durable run as `COMPLETED`; its persisted execution graph showed both step records as `COMPLETED`, two steps, two attempts, zero retries, and about 1.66 seconds total duration. The request body was checked to contain real handler IDs and `depends_on`, and to omit editor-only positions. No external inference was performed. The run had no diagnostic spans, so this proves workflow/step state persistence, not populated distributed tracing or replay.

The browser test exposed and drove two fixes: dragged nodes could overlap or fall outside the visible canvas, and a controlled React Flow state cleanup rendered new nodes only in the inspector. Collision-aware placement and parent-to-canvas state synchronization fixed both; the same end-to-end journey then passed.

Latest screenshot artifacts are written under `target/local-full-stack-browser-acceptance/playwright/test-results/` by the Playwright spec: empty editor, node library, connected graph with inspector, cycle-validation error, validated graph, and coordinator run page. Latest render benchmark JSON is at `target/local-full-stack-browser-acceptance/workflow-builder-render-benchmark.json`.

### Current editor performance sample

`web/e2e/workflow-builder-performance.spec.ts` constructs drafts from the real first-50 coordinator handler allowlist and measures reload through all graph nodes appearing in the DOM. The sample used headless Edge 156, 1280×720 viewport, 12 logical cores, and an 8 GiB browser-reported device-memory value.

| Nodes | Ready time after reload (ms) | Serialized draft bytes | JS heap sample (MB) |
|---:|---:|---:|---:|
| 10 | 1,258 | 3,210 | 34.8 |
| 50 | 2,086 | 16,099 | 60.6 |
| 100 | 2,614 | 32,456 | 65.1 |
| 256 | 4,165 | 83,821 | 82.5 |

The timing includes reload, coordinator handler API request, React hydration, and node rendering; it is not pure canvas CPU time or a 60 fps interaction claim. Heap values are post-render `performance.memory` samples; garbage collection makes the sequence non-monotonic, so 82.5 MB is the largest observed sample, not a guaranteed peak. Pan/zoom frame timing, drag latency, validation time, serialization CPU time, and long trace rendering remain unmeasured.

### Current verification ledger

| Check | Result |
|---|---|
| Full frontend Vitest suite | PASS — 33 files, 269 tests |
| TypeScript | PASS — `npm run typecheck` |
| ESLint | PASS — `npm run lint` |
| Production build | PASS — `npm run build` |
| Focused real-browser workflow journey | PASS — real Edge, local Studio and coordinator; creates a real workflow run |
| 10/50/100/256-node browser render benchmark | PASS — raw JSON artifact retained |
| Live LLM inference | NOT RUN — not authorized for this task |

### Product boundary and remaining gaps

This editor is a graph authoring layer over the existing dependency DAG, not a separate execution engine. The only palette nodes are handlers actually returned by the coordinator's existing first-50 allowlist. Edges represent `depends_on` readiness only; explicit JSON inputs remain independent because the runtime has no output mapping/interpolation contract. Studio's “Save draft” stores layout and form state in this browser's local storage because the coordinator exposes no mutable workflow-definition endpoint; create submits an immutable durable run. Execution status/evidence appears on the existing coordinator run page after submission rather than animating each canvas node. LLM/model, RAG, provider, evaluation, approval, edge-insertion, and tool-specific visual nodes are unavailable unless backed by actual executable coordinator contracts.
