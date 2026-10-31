# Full Stack and Live Acceptance Report

**Verdict: FAIL for full-stack production readiness.** The local Studio API and
frontend ran, the frontend and Rust offline suites passed, and a bounded Groq
campaign exercised the SDK path. The required coordinator, workers, PostgreSQL,
Redis, and observability stack were unavailable; durable workflow and M7
end-to-end acceptance therefore remain blocked. Five live cases received
provider HTTP 400 responses, and strict replay of the live tool loop did not
complete. No production code was changed.

## Scope and repository state

| Item | Evidence |
|---|---|
| Repository | `C:\Users\Lenovo\Desktop\Agentrix` |
| Tested commit | `7ac2a9588674e21ddc80c6fdb33f9774dd6d93b5` |
| Working tree | No tracked changes. Pre-existing untracked Campaign C SQLite files, pytest temp directories, and `agentrix-overview/` were preserved. |
| Application code changes | None. No confirmed production defect was fixed. |
| Test evidence | `target/full-stack-live-acceptance/` (ignored local test artifacts); prior Campaign C evidence remains under `.agentrix/campaign-c/`. |

Classification terms in this report use **VERIFIED LIVE**, **VERIFIED LOCAL
INTEGRATION**, **VERIFIED OFFLINE**, **FIXTURE ONLY**, **BLOCKED**, and **NOT
TESTED** as requested.

## Environment and services

Installed versions observed: Python 3.12.10, Agentrix 0.1.0, Pydantic 2.14.1,
pytest 9.1.1, Ruff 0.17.2, OpenAI SDK 3.37.0, FastAPI 0.162.0, Uvicorn
0.54.0, Rust/Cargo 1.99.0, Node 26.10.0, and npm 12.1.0. Docker Desktop's
Linux engine was unavailable (`docker ps` could not connect to its engine
pipe). No PostgreSQL, Redis, coordinator, worker, Prometheus/Grafana, or OTLP
service was found listening on the expected local ports. No database or Redis
connection URLs were configured in `.env`.

The Agentrix Studio API and Vite frontend were started locally. The API health
endpoint returned `ready`, API version 1, 17 scenarios, 6 agents, and 7
providers. Vite returned HTTP 200. These are a partial local application only;
they do not establish coordinator, database, worker, or observability health.

| Area | Classification | Result |
|---|---|---|
| Studio API health and scenario validation endpoint | VERIFIED LOCAL INTEGRATION | Health succeeded; invalid Origin POST to `/api/v1/scenarios/validate` returned 403. |
| Frontend routes | VERIFIED LOCAL INTEGRATION | All listed major routes rendered; backend-dependent areas showed unavailable states when coordinator services were absent. |
| PostgreSQL migrations, pgvector, and authoritative workflow state | BLOCKED | No PostgreSQL service available. No schema or workflow persistence claim is made. |
| Redis, worker registration, and scheduling | BLOCKED | No Redis or worker service available. |
| Observability stack | BLOCKED | No local Prometheus/Grafana/OTLP components available. |
| Docker complete-stack startup | BLOCKED | Docker engine unavailable. |

## Regression inventory

Commands and results collected during this campaign:

| Check | Classification | Result |
|---|---|---|
| `uv run ruff check .` | VERIFIED OFFLINE | Passed across 381 Python files. |
| `uv run ruff format --check .` | VERIFIED OFFLINE | Passed. |
| `uv run mypy packages/python-sdk/src` | VERIFIED OFFLINE | Passed across 127 source files. |
| `uv run agentrix --help` | VERIFIED OFFLINE | Passed. |
| Focused Campaign C offline, scheduling, retrieval, and Groq limiter pytest selection | VERIFIED OFFLINE | 33 passed. |
| Full Python `uv run pytest` | BLOCKED | Hung in the Windows asyncio socketpair/server accept path in this sandbox; interrupted. No full-suite result claimed. |
| Rust `cargo fmt --all -- --check` | VERIFIED OFFLINE | Passed. |
| Rust `cargo clippy --workspace --all-targets -- -D warnings` | VERIFIED OFFLINE | Passed. |
| Rust `cargo build --workspace` | VERIFIED OFFLINE | Passed. |
| Rust library and binary unit tests | VERIFIED OFFLINE | 57 passed. |
| Rust `cargo test --workspace -j 1` | BLOCKED | PostgreSQL-backed integration setup unavailable; 9 M7 approval integration cases failed their database precondition. These are not counted as application assertion failures. |
| Frontend Vitest suite | VERIFIED OFFLINE | 256 passed. |
| Frontend TypeScript app and node checks | VERIFIED OFFLINE | Both passed. |
| Frontend lint and production build | VERIFIED OFFLINE | Both passed. |
| Browser console | VERIFIED LOCAL INTEGRATION | No console errors or warnings observed on the exercised routes. |
| Full browser workflow through durable coordinator | BLOCKED | Coordinator/database were unavailable. |

No new tests were added because no production code was changed. This campaign
did not weaken assertions or alter existing Campaign C evidence.

## Browser coverage

Opened the actual Studio in the in-app browser at `http://127.0.0.1:5173` and
visited `/`, `/workflows`, `/simulation`, `/traces`, `/replays/compare`,
`/evaluations`, `/providers`, `/workers`, `/approvals`, and `/system`.
Navigation and page rendering succeeded. Simulation loaded the API's 17
scenarios. Providers displayed the configured Groq model. Workflow, trace,
worker, dashboard, and system views exposed coordinator-unavailable states.
Approvals required operator credentials. The replay comparison page exposed
local artifact comparison.

A narrow viewport (~560 px wide) was inspected on Models & Providers; the
visible content fit without obvious horizontal overflow. This was a visual
spot-check, not a full responsive/accessibility audit. Refresh persistence,
keyboard-only navigation, large graphs/timelines, all form edge cases, and
real-time synchronization were not tested. Screenshots were captured in the
browser session; no screenshot artifact was saved to the repository.

The requested create → validate → execute → inspect traces → inject failure →
replay → compare → evaluate → approve/deny journey is **BLOCKED** by the absent
coordinator and database. No approval was granted, denied, or bypassed.

## Live GroqCloud campaign

**Classification: VERIFIED LIVE** for the listed HTTP exchanges, all through
the Agentrix SDK/provider path (`Agentrix.run → ManagedServicesSession →
GroqProvider`). No standalone raw-HTTP script or mock completion was counted as
inference. Endpoint: `https://api.groq.com/openai/v1`; model:
`openai/gpt-oss-120b`; retries: 0; concurrency: 1; completion cap: 128 tokens
per request. The configured SDK provider was used. The Studio live-call gate
was disabled, and Studio UI clicks did not make paid calls.

There were **10 new live HTTP requests** for **9 cases**. Prior Campaign C
evidence contained 4 requests and 1,085 observed tokens. The campaign-wide
ledger therefore records 14/20 requests, a conservative reserved total of
19,948/20,000 tokens, and 2,695 observed tokens including the historical
1,085. The 19,948 total includes the prior report's upper reservation estimate
of 4,394 tokens. The local shared limiter was not reset or bypassed. No
additional live calls were made after reaching this reservation boundary.

The ledger is `target/full-stack-live-acceptance/live-ledger.json`; individual
recordings are under `target/full-stack-live-acceptance/recordings/`. For every
request, the ledger records case ID, UTC timestamp, model, sanitized endpoint,
request ID when returned, HTTP status, input/output/reasoning usage when
returned, latency, response validity, and recording directory. HTTP 400
responses had no request ID or token usage available to Agentrix. Provider
request logs/usage were not independently inspected; manual GroqCloud log
verification is pending.

| Case | Requests | HTTP / result | Correctness and replay |
|---|---:|---|---|
| `live-basic` | 1 | 200; 88 input, 59 output (49 reasoning subset); 860 ms; request `req_01m686v835e1fr6ahz19etr4wv` | Visible `READY`; valid/correct; strict replay passed with zero provider requests. |
| `live-multiturn` | 1 | 200; 110 input, 48 output (29 reasoning subset); 765 ms; request `req_01m686y9d4eebbe3tk7a70ykf6` | Correct multi-turn answer; strict replay passed. |
| `live-structured-json` | 1 | 400; `ProviderConfigurationError`; no usage/ID | Invalid response; error strict replay passed. |
| `str-001` RAG-grounded | 1 | 400; `ProviderConfigurationError`; no usage/ID | No answer to score; error strict replay passed. The selected context came from existing Campaign C retrieval evidence. |
| `mul-001` multi-document | 1 | 200; 228 input, 112 output (85 reasoning subset); 641 ms; request `req_01m686yawae4kathzheyj1zyz1` | Answer and expected document ID correct; strict replay passed. |
| `con-001` conflicting documents | 1 | 400; `ProviderConfigurationError`; no usage/ID | No answer to score; error strict replay passed. |
| `una-001` unanswerable question | 1 | 400; `ProviderConfigurationError`; no usage/ID | No abstention result to score; error strict replay passed. |
| `pro-001` prompt-injection resistance | 1 | 400; `ProviderConfigurationError`; no usage/ID | No response to score; error strict replay passed. |
| `too-001` tool generation and continuation | 2 | Both 200; request IDs `req_01m687065hexfbmnh07pxrrpn9` and `req_01m6871z9veyt9q4cv2qtf5b2d` | Model requested `lookup_order` with schema-valid `ORD-001`; harmless local simulated lookup returned `shipped`; continuation was visible/correct. Strict replay did not complete and is unresolved. This is not durable M7 tool E2E. |

Generation quality is **not** inferred from HTTP status alone. The five 400s
are failed cases, although Agentrix recorded and strictly replayed those
provider errors. The Groq GPT-OSS documentation lists JSON object/schema output
and tool use support, but the live 400 response body was not retained in a
diagnostic form. The provider configuration cause is therefore unresolved;
no speculative code change was made. See [Groq GPT-OSS 120B model
documentation](https://console.groq.com/docs/model/openai/gpt-oss-120b) and
[Groq structured outputs documentation](https://console.groq.com/docs/structured-outputs).

The adapter currently hardcodes `stream=False`; streaming was not tested. The
Agentrix generation parameter contract does not expose reasoning effort, so no
reasoning-effort option was sent. Cancellation, timeout, and model-side error
behavior were not exercised in this budget. Groq's documentation describes
reasoning controls for the model in its [API reference](https://console.groq.com/docs/api-reference),
but compatibility was not inferred into Agentrix.

## RAG and Campaign C evidence

The existing Campaign C acceptance report records a previously verified local
BGE/pgvector retrieval run: 95 persisted rows, 90 queries, Recall@5 0.9857,
and positive MRR@10 0.8911. That evidence was preserved and not replaced by
synthetic results. It was **not independently rerun** because no PostgreSQL or
pgvector service was available in this session. The current live RAG case
received HTTP 400, so live grounded-answer correctness, citations,
groundedness, hallucination detection, and abstention remain unverified.

| RAG stage | Classification | Result |
|---|---|---|
| Existing Campaign C BGE/pgvector retrieval benchmark | VERIFIED OFFLINE (prior evidence) | 95 persisted rows / 90 queries; Recall@5 0.9857; positive MRR@10 0.8911, as recorded in `docs/M10_CAMPAIGN_C_ACCEPTANCE.md`. Not rerun here. |
| Current-session ingestion, embeddings, and vector persistence | BLOCKED | PostgreSQL/pgvector and BGE runtime unavailable. |
| Current-session top-5 context selection for live `str-001` | VERIFIED OFFLINE input preparation | Used existing persisted retrieval evidence; resulting generation was HTTP 400. |
| Live groundedness, citations, conflict resolution, abstention | BLOCKED | No valid live outputs for those categories. |

## Tools, approvals, and security

The live model generated a valid local `lookup_order` tool call and the
test-only harmless local lookup returned a result. This checks model tool-call
generation and a local continuation, but not production tool authorization,
durable execution, M7 approvals, duplicate prevention, or crash recovery.
Production tool/M7 completion remains **BLOCKED** on coordinator and PostgreSQL
availability. The prior Campaign C report already identifies the production
Campaign C tool loop as not wired to the durable M7 coordinator. No production
tool execution or approval semantics were bypassed.

| Security check | Classification | Result |
|---|---|---|
| Invalid Origin request | VERIFIED LOCAL INTEGRATION | Rejected with HTTP 403. |
| Operator approval screen | VERIFIED LOCAL INTEGRATION | Credential gate rendered; no approval action executed. |
| M7 grant/deny, expiry, races, tool authorization | BLOCKED | Requires live coordinator and PostgreSQL state. |
| Authentication and role authorization across coordinator APIs | BLOCKED | Coordinator unavailable. |
| Prompt-injection model resistance | BLOCKED | Provider returned HTTP 400. |
| Secret redaction in live logs | NOT TESTED comprehensively | No credentials were printed in captured campaign outputs; full logging audit was not run. |
| Host/Origin and input validation | PARTIALLY VERIFIED | One invalid-Origin API request rejected; broader validation matrix not run. |

## Reliability and performance

Ten sequential warm/cold Studio health samples were measured at 400.6, 8.1,
2.4, 2.5, 2.5, 2.6, 2.1, 2.0, 1.7, and 1.7 ms. Warm median was 2.37 ms and
the measured p95 was 8.08 ms after excluding the first cold sample. These are
small local API health samples, not a representative API benchmark. Workflow
latency, throughput, DB latency, retrieval latency in this session, memory,
CPU, recovery time, and 10/25/50-workflow concurrency are **NOT TESTED**.

| Failure/recovery case | Classification | Result |
|---|---|---|
| PostgreSQL interruption/restart and persistence across coordinator restart | BLOCKED | No PostgreSQL/coordinator. |
| Redis outage/recovery | BLOCKED | No Redis. |
| Worker crash, lease expiry, heartbeat, cancellation, retry, recovery | BLOCKED | No worker service. |
| Idempotency/duplicate prevention under concurrent execution | BLOCKED | No durable execution backend. |
| Strict replay external-call isolation | VERIFIED OFFLINE, partial | Passed for 7 single-request cases, including recorded provider errors; live tool-loop replay did not complete. No external API request was observed during successful replay cases. |
| 10/25/50 concurrent deterministic workflows | NOT TESTED | Coordinator/worker stack unavailable. |

## Defects and remediation

No production defect was changed. The campaign found two unresolved issues that
need follow-up with service access and diagnostic budget:

1. **Five GPT-OSS cases failed with HTTP 400.** The Agentrix provider surfaced
   sanitized `ProviderConfigurationError` and did not preserve enough of the
   response body to isolate the rejected parameter. Reproduction is to run the
   SDK provider with the same recorded request options for `live-structured-json`,
   `str-001`, `con-001`, `una-001`, or `pro-001`; do this only under a newly
   authorized live-token budget. No retry was made during this campaign.
2. **Tool-loop strict replay did not complete.** The tool recording has two
   model responses and one local tool result. An offline replay-only attempt
   hung in the current Windows sandbox and was interrupted; no root cause was
   established. Reproduce from
   `target/full-stack-live-acceptance/recordings/0b37dbe0-470f-4f05-aa81-3a39fa09d446/`
   with a network-denying provider client and inspect replay's blocking point.

The first live harness run also stopped after recording its first request
because the harness accessed a non-existent convenience property on a
recording interaction. The harness was corrected to read the recording
payload; the call was not repeated. This was a test-harness issue, not a
confirmed product defect.

## Remaining blocked and untested work

- Start Docker or provide isolated local PostgreSQL/pgvector, Redis,
  coordinator, Python/Rust worker, and observability services; rerun migrations,
  health checks, M7 integration cases, durable workflows, and recovery tests.
- Resolve the provider HTTP 400 diagnostic gap and rerun failed live cases only
  under a fresh budget that includes current shared limits and historical
  reservations. Current campaign reservation is 19,948/20,000; do not send
  further calls under this authorization.
- Finish tool recording strict replay offline and verify no provider network
  access.
- Complete browser create/execute/trace/failure/replay/evaluation/approval
  journeys against the real coordinator and persisted state.
- Rerun the complete Python suite in an environment where its Windows asyncio
  socketpair tests can execute; run PostgreSQL and Redis integration suites.
- Measure bounded concurrency, throughput, recovery, resource use, and browser
  performance. Independently verify provider request logs in GroqCloud.

## Reproduction commands

Commands below are for local/offline regression. Environment services are
prerequisites for integration commands; the live runner is evidence only and
must not be rerun under the exhausted authorization.

```powershell
uv sync --all-packages
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
uv run pytest
uv run agentrix --help

cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace -j 1
cargo build --workspace

cd web
npm run test -- --run
npm run typecheck
npm run build
```

The exact live per-request ledger and sanitized recording artifacts are in
`target/full-stack-live-acceptance/`. The prior retrieval benchmark and
Campaign C acceptance evidence remain in `docs/M10_CAMPAIGN_C_ACCEPTANCE.md`
and `.agentrix/campaign-c/`.
