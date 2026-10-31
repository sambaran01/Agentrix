# M11 Implementation Report

**Status: PARTIAL PASS — typed dataflow and PostgreSQL integration are verified; the executable LLM vertical slice is not implemented.**

## Current turn audit and plan

The requested vertical slice depends on a versioned coordinator-to-worker
credential capability and external-call durability semantics. The current run
schema has no owner credential ID; worker assignments carry resolved step
input, attempt/lease/fencing metadata, but no authorized credential reference.
The remote Python worker deliberately accepts pure handlers only, and the
coordinator selects only pure remote Python handlers. The existing Groq
adapter is reusable in the SDK, but it reads from an injected/environment
client and is not instantiated by the durable worker. Studio compiles graph
edges and the existing v1 typed bindings; its current registered-handler list
does not include the four requested node contracts.

Implementation plan: (1) establish safe isolated PostgreSQL integration; (2)
bind workflow ownership and define an attempt-scoped credential resolver while
preserving M7; (3) add four versioned handler contracts and local fixture
provider through the durable worker; (4) expose them in the current graph editor;
(5) run database and browser journeys. Item 1 passed. An offline fixture-only
version of the four worker nodes was added and unit-tested, but it is not
advertised by the running coordinator and does not resolve saved credentials.
Items 2, 4, and the LLM-specific portion of 5 remain open.

## Scope completed

This revision adds an opt-in, versioned typed input binding contract for durable
workflow DAG execution. It keeps PostgreSQL authoritative and resolves
references inside the coordinator's existing step-claim transaction. The
versioned reference can select a value from immutable workflow input or from a
completed direct dependency's output. It supports nested JSON, strict type
checks, 64-level nesting and 1 MiB payload limits. It does not evaluate text or
execute user code. Resolved input is bound to the specific durable attempt and
is what the existing worker receives. Invalid runtime references fail the run
with a sanitized `data_reference_invalid` error.

The Studio authoring slice can create explicit v1 references for workflow input
and direct dependency output, and opts into version 1 only when such mapping is
used. Existing literal JSON/string behavior remains the default.

## Acceptance status

| Requirement | Status | Evidence / limitation |
|---|---|---|
| Versioned typed references | Implemented | `docs/M11_EXECUTION_CONTRACTS.md`, `src/dataflow.rs` |
| Coordinator-side same-run resolution | Implemented and integration-tested | `versioned_dataflow_resolves_run_scoped_outputs_and_persists_each_attempt_input` passed against isolated PostgreSQL |
| Attempt-scoped resolved input | Implemented and integration-tested | Same test verifies attempt input persistence |
| Legacy input compatibility | Implemented | Unit test; integration run passed |
| Offline Input/Prompt/LLM fixture/Output worker handlers | Implemented, fixture-only | `agentrix.worker.agent_nodes.build_deterministic_agent_registry`; 4 focused tests passed; not registered in the running stack |
| Provider vault to worker model execution | Not implemented | Existing durable worker protocol has no credential resolver |
| Durable RAG node | Not implemented | Existing SDK retrieval is not wired into coordinator workers |
| Authorized registered tool execution | Not implemented | Current remote Python path is pure/allowlisted; no new effect contract |
| Server-side workflow draft revisions | Not implemented | Studio drafts remain browser-side |
| Durable strict replay of coordinator runs | Not implemented | Existing SDK replay is a separate boundary |
| Live execution state/inspection on canvas | Partial | Existing run APIs exist; M11 node evidence subscription was not implemented |
| Full-stack LLM workflow browser acceptance | Not implemented | Current runtime has no model node handler or worker credential contract |
| Live provider verification | Not run | No live inference requested or performed |

## Checks run

- `cargo test -p agentrix-coordinator --lib` — passed, 53 tests (including dataflow, JSON bounds, M7/policy, provider session and vault unit tests).
- `cargo check -p agentrix-coordinator --tests` — passed after final Rust changes.
- `cargo clippy -p agentrix-coordinator --all-targets -- -D warnings` — passed.
- `cargo build --workspace --target-dir target/m11-acceptance` — passed in an isolated target directory.
- `npm run typecheck` — passed.
- `npm test -- --run src/features/authoring/graph-model.test.ts src/features/authoring/workflow-editor-page.test.tsx` — passed, 35 tests.
- `cargo fmt --all` — completed.
- `cargo fmt --all -- --check` — passed.
- `cargo test -p agentrix-coordinator --test postgres_integration --target-dir target/m11-acceptance` — passed, 30 tests, 0 failures, against the isolated `agentrix_test_m11` database.
- `cargo test -p agentrix-coordinator --lib --target-dir target/m11-acceptance` with `AWS_LC_SYS_NO_ASM=1` and `CARGO_BUILD_JOBS=1` — passed, 53 tests, 0 failures.
- `python -m pytest tests/test_worker_agent_nodes.py -q` — passed, 4 tests, 0 failures (run elevated because Windows sandbox socketpair access prevented asyncio event-loop creation).
- `python -m pytest tests/test_groq_provider.py tests/test_studio_provider_reachability.py -q` — passed, 26 tests; 10 skipped; test clients only, no live inference.
- `python -m ruff check packages/python-sdk/src/agentrix/worker/agent_nodes.py tests/test_worker_agent_nodes.py` — passed; matching Ruff format check passed.
- `npm run typecheck` — passed during this turn.
- `npm test -- --run src/features/authoring/node-label.test.ts src/features/authoring/graph-model.test.ts src/features/authoring/workflow-editor-page.test.tsx` — passed, 3 files, 37 tests.
- A fresh `target/m11-test-link` build avoided the prior archive overwrite symptom but failed at link with MSVC `LNK1180: insufficient disk space`; the directory created for that attempt was removed after confirming its resolved path was under `target/`. Reusing `target/m11-acceptance` linked successfully.
- The first integration run reached the isolated database but failed authentication for 29 tests because the container application password was not usable from the host test process. A transient test-only login was created with `CONNECT` and `CREATE` rights scoped to `agentrix_test_m11`; the succeeding test run used it. No application database was targeted.
- The transient PostgreSQL login was revoked and dropped after the successful run; the isolated `agentrix_test_m11` database remains available.
- A subsequent library-test attempt without the matching AWS-LC build environment reproduced MSVC `LNK1114` while rebuilding its archive. Retrying with `AWS_LC_SYS_NO_ASM=1` succeeded.

## Live Studio observation

The browser opened `http://127.0.0.1:5173/workflows/new` and rendered the
coordinator-backed handler library. It listed eight handlers (one `json.*`,
seven `python.*`) and no model-call or RAG node. In a fresh, unsaved draft, two
registered nodes were added; the mapping control wrote a v1
`workflow_input` reference into the node input JSON; Validate displayed
“Workflow is valid against the coordinator contract.” No run was submitted in
that manual observation. Separately, `npx playwright test
e2e/workflow-builder.spec.ts --project local-stack` passed against the running
Studio/coordinator, submitted and completed a harmless deterministic two-step
DAG, verified persisted dependency state, and opened its trace view. This was
not an LLM/BYOK workflow. The final retest's actual coordinator execution ID was
`cbe46f32-763a-4fea-a0a8-2aa972d4651c`. Playwright artifacts are under
`target/local-full-stack-browser-acceptance/playwright/test-results/workflow-builder-visual-wo-14d4d-mits-a-real-coordinator-DAG-local-stack/`;
the passing run includes empty, populated, connected, invalid, validated, and
completed screenshots. Two earlier launch attempts failed before navigation;
the successful run used an isolated writable profile and elevated browser
launch.

## Known gaps and risk

This is not the complete M11 runtime. LLM/BYOK, RAG, registered tool, durable
record/replay, workflow revisions, live canvas node status and full browser
acceptance remain unimplemented or unverified. The new coordinator migration
must be applied by normal startup/migration flow before v1 workflow creation
can run against a database. Do not enable v1 against an older schema.

No paid inference calls, AWS calls, commits, pushes, or destructive database
operations were performed. The current M11 implementation still does not meet
the executable LLM acceptance criteria.

## Deferred single-request live verification plan

Not executed: one Groq request through the authorized Studio/coordinator/worker
path using the saved credential, model `openai/gpt-oss-120b`, no retries, and
`max_output_tokens=128`. Reserve at most 512 input plus 128 output/reasoning
tokens (640 total) before admission; proceed only after the existing gate and
shared limiter admit it. Record provider request ID, usage, and visible Studio
output. Current worker credential resolution and durable model node are absent,
so this plan cannot be run until those contracts are implemented. No inference
was authorized or performed in this turn.
