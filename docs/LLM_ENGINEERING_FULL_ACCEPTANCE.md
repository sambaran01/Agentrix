# LLM Engineering Capabilities — Full Local Acceptance

**Run date:** 2026-11-02
**Verdict:** PARTIAL. Studio now exposes real local execution paths for the
bounded RAG and prompt-injection labs, and the local evaluation/judge and
comparison APIs persist value-minimized artifacts. The requested complete
seven-capability product is not accepted: dataset lifecycle, owner-scoped
durable evaluation storage, configurable/repeatable judging, a persistent
pgvector RAG corpus workflow, broad prompt-injection guardrail coverage, live
cross-provider interoperability, and a unified executable recovery matrix are
not established by this run.

No paid provider calls were made. A local OpenAI-compatible fixture was used
for explicit browser-triggered lab requests. Local fixture output is evidence
that the configured local adapter path works; it is not live-provider or model
quality evidence.

## Capability matrix

| Capability | Backend | Studio | Tests | End-to-end evidence | Verdict |
|---|---|---|---|---|---|
| Agent execution | Rust durable workflows, saved provider credentials, authenticated worker dispatch, retries, cancellation, replay, and M11 recovery APIs exist. | Workflow editor/detail and LLM Engineering hub link to those surfaces. | Existing SDK, Rust, and PostgreSQL-gated durable tests; this run fixed SDK operator-credential propagation and authenticated process-test setup. | An existing persisted four-node BYOK workflow was inspected. The UI refused replay because that execution lacks a complete authorized recording. No new durable provider workflow/replay pair was created in this run. | PARTIAL |
| Model Evaluation Lab | Deterministic RAG scoring and bounded multi-provider comparison exist; filesystem artifact history returns metadata for persisted evaluation artifacts. | Evaluation workbench exposes scoring, judge, and comparison flows. | Full SDK/frontend suites and comparison/evaluation API tests pass. | Saved local evaluation/judge artifacts reload. There is no persisted dataset CRUD, general model-evaluation batch runner with reference scoring, or export workflow verified here. | PARTIAL |
| LLM-as-a-Judge | Groundedness endpoint invokes a separately registered judge binding and validates a fixed structured verdict. | Judge is available from Evaluations. | Judge security, malformed-output, redaction, and disabled-live-gate tests pass. | Fixture artifact `f94841c0-b115-4f6b-b2ff-7e816eaaf4fb` returned a 4/4 `fully_supported` result using rubric `agentrix-groundedness` v1. One call only; no rationale, repetition, or consistency measurement was verified. This is subjective model evidence, not ground truth. | PARTIAL |
| RAG Testing Lab | Bounded document input, chunking, retrieval, generation, deterministic ranking/citation checks, and sanitized filesystem artifacts. The configured test embedder is hash-based and non-semantic; the lab index is temporary. | `/llm-lab/rag` runs and reloads an artifact. | RAG lab API/runner tests pass. | Browser run `60e842d0-305d-4c5e-a0fd-0e4e962a1b01` reloaded after navigation. Labeled fixture metrics were Recall@k 1, Precision@k 0.2, Hit Rate@k 1, MRR 1, and nDCG 1. No owner-scoped document store, upload-to-pgvector lifecycle, or persistent index restart test was performed. | PARTIAL |
| Prompt Injection Testing | Registered Campaign C cases execute through a configured model boundary; narrow deterministic indicators and sanitized local artifacts are persisted. | `/llm-lab/prompt-injection` selects cases, runs, and reloads evidence. | Campaign, API, redaction, and UI tests pass. | Browser artifact `fe6f2dc3-0bd7-4865-a367-d6654fafd8f9` exercised one synthetic case and recorded `NO_INDICATOR_OBSERVED`. The current scan examines output indicators; it does not cover the requested attack taxonomy or prove workflow/tool authorization defenses. | PARTIAL |
| Cross-Provider Comparison | Existing comparison runner supports registered provider bindings, bounded parallelism, per-model outcomes, and persisted local artifacts. | Comparison form is available from Evaluations. | Adapter contracts and multi-provider harness tests pass using deterministic/fake providers. | No two distinct external provider adapters were configured and invoked in this run. Local fixture use is not evidence of live interoperability. | PARTIAL |
| Failure & Recovery Matrix | Coordinator has persisted attempts, ambiguous inference records, and operator recovery audit routes; the simulation fault matrix remains separate. | `/llm-lab/failure-recovery` links workflow evidence and lists ambiguous attempts when an operator session is active. | Existing durable recovery and failure tests pass; new UI explains expired operator sessions. | The coordinator endpoint returned 3 records to an authenticated local probe. The browser session had expired, so the page displayed “Operator session required” and linked to `/providers` for unlock. The page explicitly marks aggregate cross-scenario matrix data unavailable. No new crash scenario campaign was run here. | PARTIAL |

## Implemented in this continuation

- Added a trusted loopback Studio API launcher and exercised the persistent API
  on port 8766 with the current routes. The server accepts only loopback
  provider URLs for the local fixture path; API keys stay in its environment.
- Added a bounded evaluation artifact history endpoint. It lists metadata only,
  limits page size and scanning, rejects symlink/non-canonical artifact paths,
  and does not return prompts, raw answers, documents, or credentials.
- Added local fixture provider support used only after an explicit run request.
- Fixed the Python durable client to attach a configured operator credential to
  workflow creation, matching the coordinator's protected create route. The
  worker credential remains separate. Updated Rust process-test helpers to
  provision and use a test operator credential instead of bypassing auth.
- Added a specific expired-session message and unlock link for protected
  recovery evidence; kept the coordinator session HttpOnly/CSRF model intact.
- Extended the Vite proxy's narrow authorization allowlist for the protected
  ambiguous-attempt and recovery routes.

No PostgreSQL schema migration was added. Lab artifacts remain local files under
`.agentrix/studio`; they are not owner-scoped PostgreSQL evaluation records and
do not share the durable workflow database's guarantees.

## API and UI entry points

The current loopback Studio API includes:

- `GET /api/v1/providers` — configured provider metadata, never credentials.
- `GET /api/v1/evaluations/history?kind=...&limit=...&offset=...` — bounded
  metadata history for supported local artifacts.
- `GET /api/v1/evaluations/rag-lab/capabilities`,
  `POST /api/v1/evaluations/rag-lab`, and
  `GET /api/v1/evaluations/rag-lab/{artifact_id}`.
- `GET /api/v1/evaluations/prompt-injection/cases`,
  `POST /api/v1/evaluations/prompt-injection`, and
  `GET /api/v1/evaluations/prompt-injection/{artifact_id}`.
- `POST /api/v1/evaluations/groundedness` and
  `GET /api/v1/evaluations/groundedness/{artifact_id}`.
- `POST /api/v1/comparisons` and `GET /api/v1/comparisons/{artifact_id}`.

Rust durable workflow and recovery routes remain on the coordinator. Lab
artifacts are distinct from workflow state, diagnostic traces, and M2 replay
recordings. Strict replay stays offline and fails closed when an authorized
recording is absent.

Studio pages are linked from `/llm-lab`; related entry points include
`/llm-lab/rag`, `/llm-lab/prompt-injection`,
`/llm-lab/failure-recovery`, `/evaluations`, `/providers`, and `/workflows/new`.
These paths expose the implemented functions and limitations above; the
presence of a page does not mean each requested capability is complete.

## Verification results

- Python full suite: **1,306 passed, 17 skipped, 9 deselected**. The skipped
  durable database tests were separately run against the isolated test
  database: **11 passed, 1 skipped**; the skipped case requires the optional
  M4.6 disposable PostgreSQL container-restart fixture.
- Python Ruff check and formatting check: passed after the latest changes.
- Python mypy: passed after the SDK/API changes (135 Python source files).
- Rust formatting and Clippy: passed (`cargo fmt --all -- --check`,
  `cargo clippy --locked --workspace --all-targets -- -D warnings`).
- Rust workspace suite with the isolated test database: **265 passed, 0 failed,
  16 ignored** across 34 test targets. The ignored cases include process tests
  run separately below.
- Rust worker-process acceptance: **4 passed** with `test-support` enabled.
- Rust fault-injection process acceptance: **8 passed** with `test-support`,
  ignored process tests explicitly enabled, and serial execution.
- Frontend: TypeScript typecheck, ESLint, and production build passed; Vitest
  passed **298 tests across 37 files**. Vitest ran with one worker after the
  parallel attempt hit host worker-start timeouts while Cargo was compiling.
- `uv audit --locked`: exit 0; reported no known vulnerabilities or adverse
  project statuses in 98 locked packages. This is the output of this run, not a
  guarantee about future advisory feeds.
- Python mypy passed for 135 source files after the SDK/API changes. A later
  direct launcher retry failed because its configured Python interpreter was
  absent; the project-managed mypy result above is the successful verification.
- A Rust release-mode build was not run; the requested Rust format, Clippy,
  workspace, and real-process checks were run.
- The current browser regression verified the hub and recovery-page session
  guidance. It did not include a freshly created durable BYOK execution.
- Hosted CI was not run. Production readiness is not assessed.

## Persistent local runtime

The development frontend (`127.0.0.1:5174`), current Studio API
(`127.0.0.1:8766`), coordinator (`127.0.0.1:8081`), Python worker, PostgreSQL
(`127.0.0.1:5433`), Redis (`127.0.0.1:60007`), and loopback fixture
(`127.0.0.1:18765`) were left running. The browser showed a healthy coordinator
and one worker. Verify current PIDs and health before relying on these services;
do not assume a long-running process survived a later Windows session.

Start the current Studio API with `uv run python scripts/dev/run_studio_api.py`
and the frontend with the commands in `docs/DEVELOPMENT_RUNTIME.md`. Keep the
provider fixture and lab calls loopback-only. No credentials belong in browser
storage or committed environment files.

## Remaining work before full acceptance

1. Add dataset create/import/versioning, batch model evaluation, persisted
   per-case evidence, exact-match/reference metrics, comparison, and export.
2. Make judge rubrics/configuration explicit, validate rationale/evidence,
   support repeated scoring, and report consistency without treating a judge as
   objective truth.
3. Add persistent owner-scoped document ingestion and pgvector-backed RAG
   indexing, metadata filters, generation provenance, and restart-safe
   experiment comparison.
4. Expand prompt-injection campaigns to the requested categories and evaluate
   actual workflow authorization/tool-policy outcomes; separate detection from
   confirmed violations.
5. Verify at least two distinct configured provider adapters end to end, or
   keep live interoperability explicitly unverified when credentials are not
   authorized/available.
6. Build the requested executable failure/recovery scenario matrix over real
   durable workflow and operator recovery evidence.
7. Create a fresh durable loopback-provider workflow, test strict replay using
   a complete authorized recording, and verify the fixture request count does
   not change during replay.
8. Rerun every Rust/frontend gate listed by the task, inspect the exact staged
   diff for secrets, then make the authorized commit and push.

## Independent verdicts

- **Local technical acceptance:** PARTIAL; the seven-capability acceptance
  criteria are not all met.
- **Live-provider acceptance:** UNVERIFIED; no paid external call was made.
- **Release security:** report only the locked audit result above; do not infer
  that optional provider integrations are secure from it.
- **Hosted CI:** UNVERIFIED.
- **Production readiness:** NOT ASSESSED.
