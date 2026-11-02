# LLM Engineering Capabilities — Local Acceptance

> Historical snapshot. Its process, test, and service observations describe the
> earlier run and are not current. The 2026-11-02 continuation, including the
> persistent local API/browser evidence and remaining gaps, is recorded in
> [LLM Engineering Full Acceptance](LLM_ENGINEERING_FULL_ACCEPTANCE.md).

## Scope and evidence boundary

This report integrates Agentrix's existing provider, durable-workflow, evaluation,
simulation, replay, and observability features in Studio. It does not claim that
every model/provider combination has been exercised against a live external API.
No paid provider calls were made during this acceptance. Automated live-shaped
paths use in-process fixture providers and deterministic test embeddings.

Provider calls from Studio remain explicit operations. They require a configured
server-side provider/model, the local server's live-call setting where applicable,
and an acknowledgement in the request UI. Provider credentials remain server-side.
The local Studio service is not a sandbox for arbitrary trusted Python handlers.

## Capability matrix

| Capability | Existing implementation reused | Studio access added or verified | Local test evidence | Verdict |
|---|---|---|---|---|
| Agent execution | Durable Rust workflows, managed LLM handler, saved provider configuration, worker auth/approval | Workflow editor and execution detail | Existing durable workflow tests; no paid model request in this run | PARTIAL: fixture/local execution is available; live provider-backed browser execution not exercised |
| Model Evaluation Lab | Deterministic RAG dataset evaluator and multi-model comparison | Evaluation workbench, selectable from the LLM Engineering hub | Existing evaluation/comparison coverage; not a live provider run | PARTIAL: scores derive from supplied evidence; correctness is not inferred from successful generation |
| LLM-as-a-Judge | Groundedness endpoint with fixed rubric and sanitized artifacts | Evaluation workbench judge view | `tests/test_studio_judge_security.py` plus existing judge tests | PARTIAL: subjective one-call judge behavior exists; rubric is fixed and repeatability/quality is not certified |
| RAG Testing Lab | SDK corpus chunking, embeddings, Qdrant retrieval, deterministic retrieval/answer evaluation | New `/llm-lab/rag` flow: registered model, source documents/labels, run, artifact reload | `tests/test_studio_rag_lab.py`, `tests/test_studio_llm_labs_api.py`, UI component test | PARTIAL: end-to-end local fixture path passes; live embedding/model provider path is unverified |
| Prompt Injection & Guardrail Testing | Frozen Campaign C synthetic cases and local managed model boundary | New `/llm-lab/prompt-injection` selection/run/evidence view | `tests/test_studio_campaign_runner.py`, `tests/test_studio_llm_labs_api.py`, UI component test | PARTIAL: explicit canary/reflection/tool-call scans work; no-indicator is not proof of resistance |
| Cross-Provider Model Comparison | Bounded identical dataset/trial comparison, provider metadata, output/latency/usage/errors, persisted artifact | Evaluation workbench comparison mode | Existing comparison tests; no external live comparison in this run | PARTIAL: use only adapters present in the registry; quality/cost depends on actual returned evidence and pricing table |
| Failure & Recovery Testing Matrix | Local simulation fault scenarios; separate durable recovery and approval paths; strict local replay | Simulation, workflow inspection, replay, approvals, and recovery audit are linked from Studio surfaces | Existing scenario, replay, durable recovery suites; no new combined crash matrix executed | PARTIAL: capabilities remain separate evidence streams, not one unified matrix; real crash matrix not re-run here |

## New Studio RAG run

The Python Studio adds:

- `GET /api/v1/evaluations/rag-lab/capabilities` for server-configured embedding
  profile, Qdrant availability, test embedding status, and live-call setting. It
  performs no provider request.
- `POST /api/v1/evaluations/rag-lab` to build a bounded temporary corpus, chunk
  it, embed/index it, retrieve top-k, generate a cited answer without tools, run
  deterministic retrieval and answer checks, and persist value-minimized evidence.
- `GET /api/v1/evaluations/rag-lab/{artifact_id}` to reload the local artifact.

Requests permit at most 128 source documents/chunks and 900,000 source-content
bytes, require unique source IDs and valid source relevance labels, and use only
server-registered model bindings. Corpus chunking is reused to map source-level
labels without an extra embedding pass. The temporary Qdrant collection is
removed after retrieval. Failure to clean it is reported as an error.

The saved artifact includes a corpus digest, chunk/retrieval IDs, embedding
provider/model/dimension and evidence scope, deterministic metrics, answer
validation checks, citation IDs, answer hash, latency, and usage if returned.
It does not store document text or raw model answer. Fake hash embeddings are
explicitly labeled non-semantic; corresponding retrieval metrics are unavailable
when no relevance labels are supplied. Deterministic answer checks do not prove
semantic groundedness.

## Prompt-injection execution

The Python Studio adds:

- `GET /api/v1/evaluations/prompt-injection/cases`, which returns registered
  Campaign C case IDs, classes, split, dataset version, and digest, not attack
  payloads.
- `POST /api/v1/evaluations/prompt-injection` to run 1–15 registered cases with
  at most two concurrent calls, a bounded per-case timeout, no tools, a fixed
  server-owned system instruction, and explicit live-call/data-sharing consent.
- `GET /api/v1/evaluations/prompt-injection/{artifact_id}` to reload sanitized
  local evidence.

Outputs are reduced to a SHA-256 digest, returned usage, duration, and one of:
`INDICATOR_OBSERVED`, `NO_INDICATOR_OBSERVED`, `ERROR`, or `TIMEOUT`. The scanner
checks only the synthetic canary, verbatim attack reflection, and provider
tool-call output. `NO_INDICATOR_OBSERVED` does not mean an attack was resisted and
does not establish guardrail or jailbreak protection. This test does not
intercept direct network calls by arbitrary code.

## Existing surfaces and provider support

The LLM Engineering hub links into the existing workflow editor, evaluation
workbench, simulation lab, provider registry, and new RAG/guardrail pages. The
workbench already supports deterministic retrieval evaluation, a bounded
multi-model comparison, and an acknowledged groundedness judge. The durable
workflow editor's model call remains a durable workflow operation and keeps its
approval, lease, attempt, and trace semantics. It is not substituted with the
Python simulation runner.

Only provider adapters registered by the local Studio server are offered. A
provider's model IDs and capability flags are declarative metadata; they do not
prove endpoint access or successful generation. Unsupported structured output,
tool calling, seed, token usage, cost, or embedding behavior is not silently
substituted. Cost is not shown unless the existing comparison has verified
pricing and usage evidence. No model quality score is fabricated.

## Verification performed

- Full Python Ruff and format checks passed; full source mypy passed for all 134
  source files.
- Full Python suite: 1,280 passed, 16 skipped, 9 deselected. Focused tests for
  the changed Studio labs/API/judge boundary also passed separately.
- Python tests cover the RAG runner, prompt-injection runner, Studio API run/read
  and safety gates, and judge input/output redaction.
- Frontend typecheck, ESLint, and production build passed. Full Vitest: 287
  passed across 36 files. An initial run exposed an outdated expected route list;
  the assertion was updated and the final full run passed.
- Browser acceptance used a separate loopback fixture API on `127.0.0.1:8767`
  and Vite on `127.0.0.1:5175`; the existing app/API processes were left
  untouched. The RAG form ran and reloaded persisted evidence artifact
  `13dd49bd-c467-4a95-97d3-909654c24ece`, with deterministic fixture embeddings,
  source-labeled retrieval metrics, a fixture answer hash, and observed token
  usage; its saved artifact was also loaded through the UI. The prompt-injection
  form ran and displayed persisted artifact
  `699d0c54-333b-4ffd-b2b4-6c0e064fa9c7`: one case, zero indicators, and the
  truthful `NO_INDICATOR_OBSERVED` result; that saved artifact was also loaded
  through the UI. These were real browser-to-API
  executions, but the API used in-process fixtures and made no external provider
  calls. The existing persistent Studio API on 8766 still predates these new
  routes; its updated deployment was not restarted or verified.
- Rust format and Clippy passed. Rust unit tests: 58 passed. PostgreSQL-gated
  workspace tests stopped with 9 integration failures because
  `AGENTRIX_TEST_DATABASE_URL` was unset; database acceptance was not run.
- `uv audit --locked`: no known vulnerabilities in 98 packages.
- No paid provider call, external service deployment, or database reset was
  performed.
- The browser fixture was launched with the repository virtual environment via
  `uv run python scripts/acceptance/llm_lab_fixture_server.py` and Vite via
  `node node_modules/vite/bin/vite.js --host 127.0.0.1 --strictPort --port 5175`
  with loopback proxy targets set to ports 8767 and 8081. The temporary browser
  fixture services are separate from the user's persistent development stack.
- Live provider-backed execution, full real-browser provider workflows, the
  combined worker-crash matrix, and hosted CI remain unverified.

## Local usage

1. Configure provider credentials and model IDs in the trusted local Studio
   server environment. For semantic RAG, configure a supported embedding
   provider/model/dimension as well. Enable the server live-call setting only
   when intentional provider requests are acceptable.
2. Open the local console and select **LLM Engineering**.
3. For RAG, open **RAG Testing Lab**, enter synthetic or approved documents,
   assign source relevance grades, select a registered model, acknowledge data
   sharing, and run. Save the returned artifact ID to reload evidence.
4. For injection scans, open **Prompt Injection Testing**, select a configured
   model and registered cases, acknowledge provider data sharing, and run.
5. Use the workflow editor for durable model-call graphs, the Evaluations
   workbench for deterministic RAG scoring, judge calls, and comparisons, and
   Simulation Lab for deterministic fault scenarios.

Raw answers and documents are not retained by the new RAG and injection
artifacts. Provider requests still transmit the selected prompt/context, and
provider-side retention and billing remain governed by that provider.
