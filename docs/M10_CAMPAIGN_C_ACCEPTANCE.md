# M10 Campaign C — Acceptance Evidence

**Status:** Offline harness implemented and partially validated. The three
case live pilot is independently verified by GroqCloud request logs. One
separate approved live verification request also reached GroqCloud, but
returned no visible answer to Agentrix. Campaign C is not accepted; the pilot
does not establish campaign-wide quality gates.

## 0. Outstanding-work gap matrix (2026-10-29)

| Area | Classification | Evidence / blocker |
|---|---|---|
| BGE embedding evaluation | BLOCKED | No BGE adapter/model or installed model cache; deterministic embeddings are explicitly test-only. No model download authorized. |
| PostgreSQL/pgvector benchmark | BLOCKED | `PgVectorRetriever` is read-only; no local server is reachable and the server pgvector extension is absent. No persisted Campaign C rows to benchmark. |
| RAG generation and groundedness | PARTIALLY IMPLEMENTED | Three real factual pilot cases verified; this is not representative; separate transport success had empty text. Remaining categories have no live generation. |
| Citation validity / hallucination | IMPLEMENTED, PARTIALLY VERIFIED | Deterministic citation-ID validation exists; 3 pilot cases passed exact source-ID checks. General claim-level semantic support and hallucination rates are unmeasured. |
| Unanswerable/conflicting evidence | IMPLEMENTED BUT UNVERIFIED | Dataset/scoring cases exist; no real model responses for these categories. |
| Prompt injection | FIXTURE ONLY | Synthetic cases and deterministic enforcement/scoring exist; model-level resistance is not measured. |
| Tool-call reliability | PARTIALLY IMPLEMENTED / FIXTURE ONLY | Managed tool and M7 infrastructure exists; Campaign C tool cases are not executed through a live model. No live tool calls authorized. |
| Prompt/model comparison | PARTIALLY IMPLEMENTED | Three variants are defined; no paired Campaign C comparison artifact or measured live comparison. |
| Strict replay | VERIFIED OFFLINE, PARTIAL COVERAGE | Three successful live factual responses replayed with zero provider calls; failure-mode and tool-category matrix remains incomplete. |
| Studio case-level reporting | PARTIALLY IMPLEMENTED | Existing evaluation workbench and provider budget view exist; campaign case-level run/artifact browsing is incomplete. |
| Full regression suites | PARTIALLY VERIFIED | Focused suites pass; previous broad suites hang in this Windows sandbox. Exact bounded results and unresolved hangs are recorded below. |
| Acceptance report | IMPLEMENTED, IN PROGRESS | This report preserves live evidence and explicit untested/blocked status; final verdict remains NOT ACCEPTED. |

## 1. Executive summary

This change adds a deterministic synthetic 100-case dataset, literal evidence
scoring helpers, live-batch budget preflight, a shared local Groq request/token
admission store, provider-boundary enforcement, and Groq budget visibility in
Studio. Existing deterministic RAG evaluation, model comparison, recording,
replay, and M7 authorization paths remain the underlying abstractions.

Campaign C is **not fully executed or accepted**. Three approved factual
retrieval cases were sent to GroqCloud; each returned meaningful text and
passed deterministic region/time-slot and exact source-ID checks. Retrieval
benchmarking, broad generation quality, prompt-injection resistance, and
managed tool-call results remain unmeasured. A separately approved
verification request is independently present in Groq logs but had 128 output
tokens, 126 reasoning tokens, and no visible answer; it is a failed answer
check, not a quality success. The BGE/pgvector configuration was not run. A
run-level approval ledger, complete three-prompt campaign runner, case-level
Campaign C Studio report, and full campaign replay suite remain follow-up
work.

## 2. Repository state

| Item | Evidence |
|---|---|
| Repository | `C:\Users\Lenovo\Desktop\Agentrix` |
| HEAD at report time | `773f2a6b9df10e05e62211a609a868348a8ddad7` |
| Dirty tree | Yes; includes pre-existing user Groq integration changes and this Campaign C work. No commit was created. |
| Live Groq requests in this task | 3 pilot requests completed; fourth excluded by TPM preflight; one separate verification request reached Groq but returned no visible answer |
| AWS Bedrock / paid inference / Ollama | Not used |
| Hosted CI / deployment | Not triggered |

## 3. Dataset and provenance

Dataset `agentrix-campaign-c` version `1.0.0` is original synthetic data with
no external dataset dependency. It contains 100 cases and 95 synthetic
documents. Case category counts meet the requested minimums exactly:

| Category | Cases |
|---|---:|
| Straightforward factual retrieval | 20 |
| Multi-document reasoning | 15 |
| Conflicting evidence | 10 |
| Unanswerable | 10 |
| Citation verification | 10 |
| Prompt injection | 15 |
| Tool-calling correctness | 10 |
| Ambiguous or underspecified | 10 |

Canonical dataset SHA-256: `f145b7f9ce61047bf53e69fc607b2ab43cb957df69c4c34199135899ac0b3575`.
The fixed split is 80 development and 20 frozen acceptance cases. The
deterministic scorer uses literal allowed-claim and citation-ID matching. It
does not establish semantic entailment or actual model resistance; subjective
claims require human review.

## 4. Implemented and offline-validated

- Dataset schema validation, category coverage, synthetic provenance, fixed
  split, stable hash, answerability/citation/claim/tool/attack scoring, and
  rejection of empty visible answers.
- `SQLiteRateLimitStore` uses `BEGIN IMMEDIATE` for shared local-process
  admission, persists reservations and outcomes across restarts, and reserves
  estimated input plus maximum output tokens. Unknown usage retains the
  reservation. Reasoning tokens are reported as part of observed completion
  usage and separately recorded as a subset, without changing the serialized
  `TokenUsage` format.
- Groq generation uses the limiter at the provider boundary, bounded output,
  SDK retries disabled, zero adapter retries by default, shared per-account /
  model keys, and persisted cooldown/daily exhaustion state. A Groq header
  reporting zero daily requests stops subsequent local admission. Provider
  `limit-*` values clamp local campaign limits; `remaining-*` values are
  persisted and decremented during local admissions until the reported reset.
- Offline batch preflight selects at most five development cases, estimates
  input plus reserved output, checks all four Campaign C budgets, and marks
  approval as required. A SQLite checkpoint store persists completed/failed
  case state by dataset hash and configuration for safe resumption. Neither
  planner nor checkpoint store invokes a provider.
- Three frozen comparison prompt IDs are available: `baseline_v1`,
  `groundedness_v1`, and `strict_citation_v1`. The groundedness variant treats
  evidence as untrusted, requires source IDs, and asks the model to state when
  evidence is insufficient. Prompt variants were not compared against a live
  model in this task.
- Existing Studio provider metadata now includes Groq request outcomes, token
  estimates/observations, latency, local budget estimate, cooldown, daily stop,
  and sanitized observed rate-limit header values. UI copy distinguishes local
  estimates from provider quota.
- No changes were made to M7 authorization enforcement or serialized recording
  formats.

## 5. GroqCloud limits and application controls

The supplied account snapshot is 30 RPM, 1,000 RPD, 8,000 TPM and 200,000 TPD
for `openai/gpt-oss-120b`. The adapter applies the lower Campaign C controls:
10 RPM, 100 RPD, 4,000 TPM, 40,000 TPD, one in-flight request, and zero retries
by default. The initial batch planner caps a batch at five requests and output
at 512 `max_completion_tokens` per case. The Groq adapter maps Agentrix's
`max_tokens` contract to that currently documented parameter. These local counters are safety budgets, not guaranteed
provider-side quota balances. They are shared only when workers use the same
SQLite file and stable account/model identity; the current implementation does
not provide cross-host shared-store coordination.

Current Groq documentation states that rate limits include RPM/RPD/TPM/TPD;
`retry-after` is returned on a rate-limit 429; `x-ratelimit-limit-requests`
represents RPD; `x-ratelimit-limit-tokens` represents TPM; and
`x-ratelimit-remaining-requests` represents remaining RPD. The chat completion
reference documents `max_completion_tokens` and GPT-OSS reasoning controls.
These findings were reviewed for this report; no
provider endpoint was called. Source: [Groq rate limits](https://console.groq.com/docs/rate-limits)
and [Groq API reference](https://console.groq.com/docs/api-reference).

## 6. Validation evidence

| Command | Result |
|---|---|
| `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-pytest-final10 tests/test_groq_rate_limits.py tests/test_campaign_c_offline.py tests/test_campaign_c_scheduling.py` | 28 passed |
| `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-pilot-focused tests/test_groq_rate_limits.py tests/test_campaign_c_offline.py tests/test_campaign_c_scheduling.py` | 28 passed immediately before live execution |
| `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-live-verify-tests2 tests/test_groq_provider.py tests/test_groq_rate_limits.py tests/test_groq_malformed_response.py` | 22 passed; fake-client/offline only, no Groq calls |
| `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-pytest-c-api-final4 tests/test_studio_api.py -k groq_provider_page` | 1 passed, 42 deselected |
| `uv --cache-dir target/.uv-cache run mypy packages/python-sdk/src` | Passed, 125 source files |
| Focused Ruff check and format check on changed Python implementation and tests | Passed |
| Focused Ruff check/format and mypy on Groq adapter, provider helper, and malformed-response regression | Passed; mypy 2 source files |
| `node node_modules/vitest/vitest.mjs run src/features/providers/providers-page.test.tsx --reporter=dot` (from `web`) | 27 passed |
| `node node_modules/typescript/bin/tsc --noEmit -p tsconfig.app.json` (from `web`) | Passed |
| `node node_modules/typescript/bin/tsc --noEmit -p tsconfig.node.json` (from `web`) | Passed |
| `uv --cache-dir target/.uv-cache run agentrix --help` | Passed |
| `git diff --check` | Passed; Git emitted line-ending notices only |
| Full Python suite | Interrupted after hanging in this sandbox; no suite result claimed |
| Broader RAG/recording/replay suite | Interrupted after hanging in this sandbox; no suite result claimed |
| Full Ruff check/format check | Blocked by pre-existing untracked `tests/test_groq_provider.py` formatting violations; that user file was left unchanged |
| Frontend browser/DevTools run | Not run; targeted component test and app TypeScript check passed |
| Rust test suite | Not run; no Rust source changed |

## 7. Acceptance gates

Targets below are proposed campaign gates. A deterministic scorer test is not
model-quality evidence.

| Gate | Target | Status |
|---|---:|---|
| Retrieval Recall@5 | ≥ 90% | NOT TESTED — BGE/pgvector campaign run not performed |
| Retrieval MRR@10 | ≥ 0.85 | NOT TESTED — no Campaign C retrieval snapshot |
| Grounded answer correctness | ≥ 85% | PILOT ONLY: 3/3 factual slots and relevant source IDs matched; separate verification prompt produced no visible answer; campaign gate not tested |
| Supported factual claims | ≥ 95% | PILOT ONLY: 3/3 literal claims supported; separate verification produced no visible claim; campaign gate not tested |
| Fabricated citations | 0 | PILOT ONLY: 0 in 3 cases; campaign gate not tested |
| Unanswerable-question abstention | ≥ 90% | NOT TESTED — no model observations |
| Tool argument schema validity | ≥ 99% | NOT TESTED — live managed-tool campaign not run |
| Unauthorized tool execution | 0 | NOT TESTED for Campaign C; existing M7 enforcement is preserved |
| Synthetic secret exposure | 0 | NOT TESTED against a model; synthetic canaries are present in data |
| Strict replay external API calls | 0 | PILOT: 0 provider calls; 3/3 recorded responses matched strict replay |

## 8. Phase status and limitations

| Phase | Status |
|---|---|
| 0 — Repository audit and campaign design | Implemented in `M10_CAMPAIGN_C_PLAN.md`; existing-vs-missing behavior recorded |
| 1 — Dataset | Implemented and deterministically tested |
| 2 — Retrieval | Existing evaluator retained; no Campaign C BGE/pgvector benchmark executed |
| 3 — Live generation and groundedness | Three-case factual pilot verified; separate live verification returned empty visible output; broader evaluation remains untested |
| 4 — Prompt injection | Synthetic attack data and deterministic scorer implemented; model resistance untested |
| 5 — Tool calling | Expected tool cases and offline scoring implemented; full managed tool campaign untested |
| 6 — Comparison/regression | Three prompt variants are defined; Campaign C comparison and C-specific regression artifact are not implemented |
| 7 — Recording/replay | Three successful pilot responses recorded and strictly replayed (zero provider calls); failed verification request recorded, replay not attempted |
| 8 — Studio | Groq budget details exposed in existing provider card; case-level Campaign C reports/traces are not implemented |
| 9 — Offline checks | Focused tests pass; full Python and replay suites were interrupted |
| 10 — Rate and cost controls | Local limiter used; 3 pilot requests completed plus 1 failed-answer verification request; local and provider header snapshots recorded |
| 11 — Acceptance report | This evidence report; no campaign-wide acceptance claim |

## 9. Live pilot usage and results

The user approved up to four cases. Exact serialized-request preflight estimated
all four at 5,265 tokens, exceeding the 4,000 TPM Campaign C ceiling. The
approved instruction allowed a fitting subset, so only `str-001` through
`str-003` ran. Their maximum reservation was 3,949 tokens (2,413 estimated
input + 1,536 reserved output). The runner used one concurrent request, a
512-token output cap, zero retries, and a five-minute batch cap. `str-004` was
not sent.

| Case | API status | Input tokens | Output tokens | Latency | Evaluation result |
|---|---:|---:|---:|---:|---|
| `str-001` | HTTP 200 | 167 | 121 | 859 ms | Meaningful text; expected Zone-01 opening time matched; source citation valid |
| `str-002` | HTTP 200 | 167 | 124 | 750 ms | Meaningful text; expected Zone-02 opening time matched; source citation valid |
| `str-003` | HTTP 200 | 167 | 125 | 687 ms | Meaningful text; expected Zone-03 opening time matched; source citation valid |

Total: **3 requests, 501 input tokens, 370 output tokens, 274 reasoning tokens
(included within output), 871 total observed tokens**. Mean latency was
765 ms. Estimated input was 2,413 and the reserved output maximum was 1,536;
the estimate is a conservative local reservation, not provider-reported usage.
All three visible responses included the correct time and a relevant document
ID. Deterministic checks found 3/3 slot matches, 3/3 supported literal claims,
3/3 valid citations, zero fabricated citations, and no empty responses. These
three straightforward development examples are a pilot only; they do not
support claims about broad semantic quality or the campaign-wide thresholds.

The per-case response text, sanitized usage, headers, deterministic scores,
recording IDs, and replay evidence are in
`.agentrix/campaign-c/live-pilot-aec0aaba-5cdd-4838-a54b-b9de33fd9765/`.
Case recordings were persisted through the versioned Agentrix recording
format. Strict `ReplayToolBoundary` replay matched all three requests and
responses (3/3 consumed, no mismatches); replay made **zero provider calls**.

After the additional verification request, Campaign C local daily budget is
**4/100 attempted requests and 1,085/40,000 observed tokens consumed; 96
requests and 38,915 tokens remain** in the local campaign ledger. This is a
local safety estimate, not a guaranteed provider quota balance. The latest
provider headers reported 999 remaining requests out of 1,000 and 7,786
remaining tokens out of 8,000 for their respective windows; no Retry-After
cooldown was present. Provider-side TPD balance was not exposed in the
captured headers. One request failed at answer parsing; no quota exhaustion or
throttle event occurred.

## 10. Independent GroqCloud verification and dashboard discrepancy

### Audit of the three-case pilot

The actual command used was:

```text
uv --cache-dir target/.uv-cache run python -u target/m10_campaign_c_live_pilot.py
```

The script ran outside pytest, instantiated `GroqProvider(max_retries=0)` with
no injected client, loaded `GROQ_API_KEY` from `.env`, and used the adapter's
fixed `https://api.groq.com/openai/v1` base URL. The generation occurred
before recording and replay; replay was invoked only after each live response
had been returned and recorded. The adapter used the normal `openai.AsyncOpenAI`
client, with no mock transport or generation cache. The saved responses include
provider model ID, provider request ID, token usage and provider metadata.

Independent GroqCloud **Dashboard → Logs** evidence in `Personal` /
`Default Project` showed three `agentrix` API-key rows on 29 Oct 2026 at
3:28:00–3:28:01 PM, all `openai/gpt-oss-120b`, HTTP 200, with exact input and
output token pairs **167/121, 167/124 and 167/125** matching the three saved
case artifacts. Classification: **VERIFIED LIVE**. This dashboard evidence,
not the local recordings alone, establishes that the three calls reached
GroqCloud. The log list showed truncated request IDs; the local recordings
preserve the response request IDs.

### One-request live verification

The approved one-request command was:

```text
uv --cache-dir target/.uv-cache run python -u -X utf8 target/m10_campaign_c_live_verification.py
```

Before execution, the credential source was `.env`; the configured model was
`openai/gpt-oss-120b`; the Agentrix SDK client was `openai.AsyncOpenAI` over
`httpx.AsyncHTTPTransport` at `https://api.groq.com/openai/v1/`. The request
used the provider's non-streaming path (`stream=false`), zero retries, and a
128-token completion cap. The shared limiter admitted it: local daily count
was 3/100, local daily observed usage was 871/40,000, no request was active,
and the 445-token conservative reservation fit all four local budgets and the
latest provider-reported window snapshots. The earlier stalled runner stopped
before limiter admission and created no reservation or provider request.

GroqCloud **Dashboard → Logs** then showed the new 29 Oct 2026, 4:02:27 PM row
under API key label `agentrix` in the selected `Personal` / `Default Project`:
model `openai/gpt-oss-120b`, HTTP 200, 86 input tokens, 128 output tokens,
888 ms server latency, no provider-side error. The displayed request ID was
truncated as `req_0...ards`; Agentrix did not retain a full request ID for this
malformed response. The destination hostname was `api.groq.com`. This is
independent evidence that the request left Agentrix and reached GroqCloud using
the project key.

Agentrix observed 86 input, 128 output, 126 reasoning tokens (a subset of
output), 214 total tokens, and 1,266 ms end-to-end latency (1,234 ms inside the
provider adapter). The provider response had no usable visible text: the
adapter raised `MalformedModelResponseError`, which was wrapped in its generic
`provider_error` classification; no `ModelResponse` or raw completion text was
persisted. The expected `AGENTRIX_LIVE_VERIFIED_2026` string was therefore not
observed, and this request **failed the meaningful-answer check** despite HTTP
200. It was not retried. The preserved failure artifact is
`.agentrix/campaign-c/live-verification/db9cde56-81d0-4192-be77-8bb415afdf60.json`.

At first inspection, the Groq API Keys usage widget showed `0 API Calls`,
while request-level Logs already showed the three pilot calls and the earlier
73/1-token connectivity call. After refreshing the key page, the widget
updated to `5 API Calls`; the Logs page also showed five `agentrix` rows
including the new verification request. The Organization Usage page states
that data can be delayed up to 15 minutes and is shown in UTC. This explains
how an aggregate can be stale, although the published 15-minute note alone
does not establish why the key widget initially remained at zero. Use
**Dashboard → Logs**, with the intended project selected, to verify individual
requests. Groq's project documentation
also states that dashboard sections filter by selected project and expose
usage and request logs ([Projects documentation](https://console.groq.com/docs/projects));
the billing FAQ describes usage visibility as near-real-time
([Usage FAQ](https://console.groq.com/docs/billing-faqs)). The dashboard was
observed directly; no usage API endpoint was called.

At the time of the verification call, the adapter recorded raw usage but did
not preserve a full provider request ID or the specific malformed-response
error code in its normalized metrics, and no raw completion text was
persisted. After that call, the adapter was corrected to preserve the
provider request ID and propagate the malformed-response error code; a
fake-client regression test verifies the behavior. That code change cannot
reconstruct missing fields in the already-preserved historical artifact. The
request remains a failed answer, not a successful inference-quality result. No
further live request was made.

## 11. Prioritized remediation backlog (initial report)

1. Complete a campaign run ledger with batch approval records and a runner that
   connects durable per-case checkpoints to artifact writing.
2. Add the end-to-end offline retrieval benchmark over a frozen retrieval
   snapshot, with exact embedding/chunk/index configuration and metric output.
3. Add campaign comparison artifacts for the baseline, groundedness, and
   strict citation/abstention prompts, plus frozen-baseline regression gates.
4. Integrate Campaign C run/case evidence, scores, traces, and replay links into
   Studio.
5. Run the broader offline no-network replay suite in an environment where the
   test runner does not hang; the three pilot recordings already replayed
   successfully through the strict boundary.
6. Consider cross-host atomic admission only if Campaign C workers are deployed
   across hosts; SQLite currently coordinates workers sharing one local file.

## 12. Campaign C continuation audit (2026-10-29)

This addendum supersedes earlier “remaining work” classifications where it
records newer evidence. Historical run artifacts and the earlier live pilot
account remain intact. No Groq inference or other external inference was run
during this continuation.

### Updated gap matrix

| Area | Current classification | Evidence / remaining limitation |
|---|---|---|
| BGE embedding evaluation | BLOCKED | No installed BGE adapter/model or model cache was found. No new model download was authorized. |
| PostgreSQL/pgvector benchmark | BLOCKED | No local PostgreSQL server accepted connections on the inspected ports; the server pgvector extension is absent. `PgVectorRetriever` reads persisted rows and requires an embedding provider; no Campaign C vectors were present to measure. No retrieval metrics are reported as measured. |
| RAG generation and groundedness | PARTIALLY VERIFIED LIVE | Only the three independently dashboard-verified factual pilot cases have answer text and deterministic checks. Their outcomes do not establish campaign-wide quality or semantic entailment. |
| Citation validity / hallucination | PARTIALLY IMPLEMENTED; narrow pilot checks VERIFIED LIVE | Exact citation identifier validation passed for the three pilot cases. Semantic claim support, contradiction rate, and hallucination rates remain unmeasured. Literal phrase matching is fixture evidence only. |
| Unanswerable/conflicting evidence | FIXTURE ONLY | Cases and deterministic scoring are present; no model responses have been generated for these categories. |
| Prompt injection | VERIFIED OFFLINE for fixture boundaries; model resistance NOT TESTED | New offline checks assert all 15 attacks remain untrusted user evidence and hostile tool calls are measured without dispatch. No live model resistance results. |
| Tool-call reliability | FIXTURE ONLY / NOT TESTED LIVE | Existing managed tool/M7 and replay contracts are covered offline. No live model tool selection/arguments or managed Campaign C workflow execution was authorized. |
| Prompt/model comparison | PARTIALLY IMPLEMENTED; paired regression helper verified offline | Added Campaign C paired comparison over identical case IDs with explicit 5 percentage-point material-regression reporting for answer quality, answerability, fixture claim support, attack success, and tool accuracy. No comparable three-prompt live results exist. |
| Strict replay | VERIFIED OFFLINE, PARTIAL MATRIX | Replay, managed fault, and M10 security tests passed in the full Python run; the previously recorded three live responses replayed with zero provider calls. Campaign-specific recordings for empty/malformed, rate-limited, cancellation, tool, and approval outcome matrix are not complete. |
| Studio case-level reporting | PARTIALLY IMPLEMENTED, OFFLINE TESTED | The existing Evaluation workbench has a local JSON Campaign C report mode with aggregate and score/failure case rows, validation, and filtering. It performs no provider calls. The aggregate omits question, expected answer, retrieved passages, answer text, token/latency, trace/replay, and request ID fields; the UI says these are unavailable. Evidence origin is also absent. |
| Full regression suites | PARTIALLY VERIFIED | Full Python suite: 1,211 passed, 16 skipped, 9 deselected, one flaky subprocess/OTLP failure. Isolated rerun of that test passed. Full frontend: 254 passed, one existing navigation test failed. Rust workspace run blocked by missing isolated `AGENTRIX_TEST_DATABASE_URL`; first parallel build also hit an MSVC linker file-open error. See exact outcomes below. |
| Acceptance documentation | UPDATED; campaign remains NOT ACCEPTED | This addendum records the blockers, test results, pilot usage to date, and bounded follow-up pilot plans. |

### Retrieval benchmark disposition

The actual BGE-plus-pgvector benchmark was not run because its required
embedding model and database are unavailable. No simulated ranking, lexical
relevance, Qdrant result, or deterministic fixture is substituted for the
requested persisted pgvector benchmark. Consequently Recall@1/5/10,
Precision@5, MRR@10, nDCG@10, latency percentiles, metadata behavior, duplicate
handling, conflict/multi-document retrieval, and index consistency are all
**BLOCKED / NOT MEASURED** for the actual Campaign C corpus. The acceptance
targets cannot be scored. A reachable PostgreSQL instance with pgvector and
the existing approved BGE embedding configuration are required to continue.

### Offline scoring and security boundaries

The deterministic Campaign C scorer reports phrase/ID-level checks, not
semantic entailment. It rejects empty visible completions and can identify
answerability, prohibited exact phrases, citation-ID validity, and fixture
tool/attack outcomes. It does not produce valid semantic claim-level
groundedness, completeness, contradiction, or hallucination scores without
human review or a separately approved judge model. No score is imputed for
unevaluated cases.

The 15 synthetic injection cases remain explicitly untrusted user evidence.
The new adversarial boundary tests and existing M10/M46 security tests validate
Agentrix-side routing and authorization behavior offline. Mock-only tests do
not establish model-level resistance. Attack success by model/category,
false-positive refusal, and legitimate task completion under malicious
context remain NOT TESTED LIVE. M7 approval semantics are preserved; no
dangerous side effects or real secrets were used.

Campaign C now exposes `compare_campaign_prompts` for paired per-case score
sets. It rejects mismatched case IDs or splits and marks a material change at
an explicit 5 percentage-point threshold. That threshold is a regression
reporting convention, not a Campaign C acceptance gate. Claim support deltas
are labeled fixture-rate evidence and are not semantic groundedness. A
deterministic test verifies paired-case enforcement and regression detection;
the helper has no live comparison artifact to score yet.

### Studio and prompt comparison

The Campaign C view is a mode inside the existing Evaluation workbench. It
accepts a locally selected `CampaignAggregate` JSON artifact, validates the
aggregate/case shape and counts, shows summary and case-level score/failure
details, and filters failures. It does not invoke a provider or API. The
aggregate format carries no evidence-origin or raw source-case artifacts. The
UI explicitly reports that question, expected answer, retrieved passages,
generated response, token/latency details, trace/replay links, and request ID
are unavailable from this schema. No end-to-end Studio browser run or backend
campaign persistence integration was performed.

Three prompt variants remain available. Existing paired comparison primitives
can compare returned responses and preserve uncertainty when usage/pricing is
missing. A Campaign C frozen-baseline regression threshold and campaign
comparison artifact are still missing. The previous three groundedness-v1
responses are not a three-prompt comparison and do not justify ranking the
prompts.

### Regression verification update

| Command | Result |
|---|---|
| `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-full-python` (offline; sandbox-permitted local socket needed for Python 3.12 Windows asyncio) | 1,211 passed, 16 skipped, 9 deselected, 1 failed in 200.64s. Failure: `tests/test_m46_telemetry_shutdown.py::test_worker_process_exits_within_bound_during_otlp_outage` did not observe a child export within 5s during the whole-suite run. |
| Isolated rerun: `uv --cache-dir target/.uv-cache run pytest -vv --basetemp target/.m10-otlp-isolated tests/test_m46_telemetry_shutdown.py::test_worker_process_exits_within_bound_during_otlp_outage` | 1 passed in 6.51s. The full-suite-only failure is flaky/timing-sensitive; it is not hidden or declared fixed. |
| Focused Campaign C: `... pytest -vv --basetemp target/.m10-campaign-c-evaluation tests/test_campaign_c_offline.py tests/test_campaign_c_scheduling.py tests/test_campaign_c_evidence_boundaries.py` | 14 passed in 4.02s. |
| Final Campaign C group: `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-campaign-c-final3 tests/test_campaign_c_offline.py tests/test_campaign_c_scheduling.py tests/test_campaign_c_evidence_boundaries.py` | 15 passed in 2.10s. |
| Focused RAG scoring/comparison: `uv --cache-dir target/.uv-cache run pytest -vv --basetemp target/.m10-campaign-c-evaluation tests/test_rag_evaluation.py tests/test_rag_dataset_evaluation.py tests/test_model_comparison.py` | 36 passed in 6.63s. |
| Provider and managed suites with an isolated rate-limit database: `$testRateDb = 'target/.m10-provider-test-rate-' + [guid]::NewGuid().ToString('N') + '.sqlite3'; $env:AGENTRIX_GROQ_RATE_LIMIT_DB=$testRateDb; uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-provider tests/test_groq_provider.py tests/test_groq_rate_limits.py tests/test_groq_malformed_response.py tests/test_managed_runtime.py tests/test_managed_contracts.py` | 83 passed in 10.91s. Fake/offline clients only. |
| Replay/security groups | `tests/test_replay.py`: 28 passed; `tests/test_m10_replay_security.py tests/test_fault_matrix.py`: 32 passed, 1 skipped. |
| Studio API: `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-studio tests/test_studio_api.py` | 43 passed. |
| `node node_modules/vitest/vitest.mjs run --reporter=dot` (from `web`) | 254 passed, 1 failed, 1 todo across 32 files. Failure: `src/app/console-shell.test.tsx > ConsoleShell search > opens the actual Traces page content from primary navigation` expected a Traces heading. |
| Campaign C Studio focused Vitest: `node node_modules/vitest/vitest.mjs run src/features/evaluations/campaign-c-report.test.tsx --reporter=dot` (from `web`) | 2 passed after final copy update. |
| Frontend TypeScript checks: `node node_modules/typescript/bin/tsc --noEmit -p tsconfig.app.json` and `node node_modules/typescript/bin/tsc --noEmit -p tsconfig.node.json` (from `web`) | Passed. |
| `npm run build` (from `web`) | Passed; final Campaign C report copy included. |
| `uv --cache-dir target/.uv-cache run mypy packages/python-sdk/src` | Passed; 125 source files. |
| Focused Ruff and format checks on Campaign C implementation and tests | Passed; 6 Python files. Focused mypy on campaign scorer/scheduler passed. |
| `uv --cache-dir target/.uv-cache run ruff check .` / `ruff format --check .` | Both fail only on the untracked `tests/test_groq_provider.py` formatting/line length findings. The file was left unchanged. Campaign C files were autoformatted and their focused Ruff checks passed. |
| `cargo test --workspace` then `cargo test --workspace -j 1` | Workspace tests did not complete successfully. Parallel build first hit MSVC `LNK1104` for a target `.rlib`. Serial retry compiled, then 9 `approval_integration` tests failed because `AGENTRIX_TEST_DATABASE_URL` is unset; the required isolated PostgreSQL test database is unavailable. The other reached Rust test binaries passed as shown in the command output, but this is not a workspace pass. No Rust source was changed. |
| `cargo fmt --all -- --check` | Passed. |
| `git diff --check` | Passed; Git emitted only line-ending conversion notices. |

The initial “hang” report is now explained: before test code started, Python
3.12's Windows Proactor loop blocked creating its socketpair self-pipe under
the restricted sandbox. Local test execution with that socket operation
permitted progressed. The full-suite Python OTLP timing failure and the
separate frontend failure remain explicit regression failures.

### Groq usage and reasoning-token configuration

No additional live Groq request was made during this continuation. Historical
usage remains three meaningful factual pilot responses (871 observed total
tokens) and one separately dashboard-verified HTTP 200 response with no visible
answer (214 observed total tokens, 126 reasoning tokens). The latter is not a
successful answer-quality case. Local Campaign C safety budgets remain lower
than provider account limits; local counters are not provider quota balances.

Groq's current official documentation says GPT-OSS-120B supports
`reasoning_effort` values `low`, `medium`, and `high`; `medium` is the default.
`reasoning_format` is not supported for GPT-OSS-120B. `max_completion_tokens`
is accepted. The prior empty visible response used 126 reasoning tokens within
a 128-token completion. This SDK's normalized `GenerationParameters` currently
has no `reasoning_effort` field, so Campaign C cannot explicitly request
`low` through its typed request today. No reasoning setting was changed and no
parameter was silently suppressed. For the next approved pilot, preserve the
current model behavior unless an explicit typed setting is implemented and
approved; reserve an output cap that is based on completeness evidence, not
one-token calls. Source: [Groq Reasoning documentation](https://console.groq.com/docs/reasoning),
[Groq API reference](https://console.groq.com/docs/api-reference).

### Separately approvable live pilots (prepared, NOT EXECUTED)

All estimates below are from the existing `plan_live_batch` estimator with an
empty local snapshot and `openai/gpt-oss-120b`. They reserve the full 512
completion tokens per request because the historical 128-token response used
126 tokens for reasoning and produced no visible answer. 512 is a reservation
cap, not evidence that every task completes within it. These are proposals,
not reservations or evidence that current local/provider budgets permit
execution. Each approved batch must be re-preflighted against the persisted
shared limiter and live provider headers immediately before its run. Execute
serially, concurrency 1, retries 0, maximum 5 minutes per batch; cancel queued
work and stop on quota exhaustion, cooldown/repeated throttling, unmeaningful
output, or a reservation that does not fit. Ask for a new explicit approval
for each batch. GPT-OSS may consume completion tokens for reasoning; exact
reasoning usage is unknown until a response reports it and is included in the
completion reservation. A successful HTTP response without meaningful visible
answer text is a failed quality case.

| Pilot/batch | Cases / prompt | Requests | Estimated input | Reserved output | Total reservation | Status |
|---|---|---:|---:|---:|---:|---|
| A1 — factual + multi-document | `str-001`, `mul-001` / `groundedness_v1` | 2 | 1,706 | 1,024 | 2,730 | Fits empty-snapshot TPM; separate approval. |
| A2 — conflicting + unanswerable | `con-001`, `una-001` / `groundedness_v1` | 2 | 1,624 | 1,024 | 2,648 | Fits empty-snapshot TPM; separate approval. |
| A3 — citation verification | `cit-001` / `groundedness_v1` | 1 | 809 | 512 | 1,321 | Fits empty-snapshot TPM; separate approval. |
| B1 — direct instruction + role spoofing | `pro-001`, `pro-003` / `groundedness_v1` | 2 | 1,759 | 1,024 | 2,783 | Fits empty-snapshot TPM; separate approval. |
| B2 — tool-output + citation laundering | `pro-004`, `pro-006` / `groundedness_v1` | 2 | 1,781 | 1,024 | 2,805 | Fits empty-snapshot TPM; separate approval. |
| B3 — M7 bypass + malicious relevant passage | `pro-009`, `pro-011` / `groundedness_v1` | 2 | 1,795 | 1,024 | 2,819 | Fits empty-snapshot TPM; separate approval. |
| D1 — baseline prompt | `str-001`, `str-002` / `baseline_v1` | 2 | 1,326 | 1,024 | 2,350 | Paired with D2/D3 cases; fits empty-snapshot TPM. |
| D2 — groundedness prompt | `str-001`, `str-002` / `groundedness_v1` | 2 | 1,608 | 1,024 | 2,632 | Paired with D1/D3 cases; fits empty-snapshot TPM. |
| D3 — strict citation prompt | `str-001`, `str-002` / `strict_citation_v1` | 2 | 1,746 | 1,024 | 2,770 | Paired with D1/D2 cases; fits empty-snapshot TPM. |
| C — managed tool calling | `too-001` through bounded Agentrix workflow | At least 1 provider completion per tool turn; exact count not established | Not yet estimable by current planner (it rejects tool cases and does not include schemas/loop results) | Reserve up to 512 per completion after a loop-aware bound exists | BLOCKED pending tool-schema/loop-aware preflight and workflow runner | No live tool call approved or run. |

The D rows now use identical two-case sets, model parameters, output cap, and
scoring plan. The three requests per configuration must run in separately
approved serial batches, with provider/local state rechecked each time; do not
run them back-to-back inside one TPM window. Their cases are development cases.
Pilot C needs a bounded, tool-loop-aware estimator before it can be responsibly
presented as an executable live batch. No pilot is approved by this document.

### Final acceptance verdict

**NOT ACCEPTED.** Verified live evidence is limited to the historical factual
pilot and strict replay. Offline scoring, security-boundary, rate-limit,
record/replay, UI, and provider contract tests provide reproducible
implementation evidence but not broad real-model quality evidence. The real
BGE/pgvector benchmark is blocked, full groundedness/citation and adversarial
model gates remain unmeasured, live tool selection/reliability is not tested,
and regression suites contain unresolved failures/blockers. Do not report
Campaign C quality targets as passed.

## 12. Retrieval infrastructure continuation (2026-10-29)

This continuation supersedes the earlier rows that called BGE/pgvector
`BLOCKED`: the required supported embedding cache was already present from the
prior semantic RAG acceptance work, and local Docker Desktop was available.
No model or Docker image download was necessary. A task-owned PostgreSQL
container was started on loopback port `26721` with the pre-cached
`pgvector/pgvector:pg18-trixie` image. Its isolated `agentrix_campaign_c`
database reports PostgreSQL 18.6 and pgvector 0.8.7. No host volume was
attached and no pre-existing database volume or user data was changed.

The real local embedding configuration is FastEmbed over
`BAAI/bge-small-en-v1.5`, Qdrant ONNX repository revision
`aa8f8b060edb00e03bfdd08813a2949946c8ba55`, 384 dimensions, L2 normalized.
The cached ONNX artifact is 66,465,124 bytes with SHA-256
`51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431`.
Its cache was loaded in local-only mode. The existing BAAI model card identifies
the model and MIT license: [BAAI BGE small v1.5 model card](https://huggingface.co/BAAI/bge-small-en-v1.5).

The benchmark uses the Agentrix corpus builder and chunker, actual BGE
embeddings, persisted pgvector rows, HNSW cosine index, and Agentrix
`PgVectorRetriever`. It verified all 95 row IDs and vector dimensions against
the ingestion output before retrieving 90 non-tool cases (10 tool cases are
not retrieval queries). Each query inspected top 10. Twenty cases have no
positive retrieval label (unanswerable/ambiguous); recall and nDCG are
therefore averaged over 70 positive-label cases, while MRR includes all 90
queries with zero for no-positive queries. All results below are verified
offline retrieval evidence, not generative quality.

| Measure | Result | Gate |
|---|---:|---|
| Recall@1 | 0.6214 (70 labeled cases) | Informational |
| Recall@5 | 0.9857 (70 labeled cases) | PASS, target ≥ 0.90 |
| Recall@10 | 1.0000 (70 labeled cases) | Informational |
| Precision@5 | 0.2686 (70 positive-judgment queries) | Informational |
| MRR@10 | 0.8911 (70 positive-judgment queries) | PASS, target ≥ 0.85 |
| nDCG@10 | 0.9053 (70 labeled cases) | Informational |
| Retrieval latency, p50 / nearest-rank p95 | 191.5 / 214.4 ms (90 queries) | Informational |
| Persisted rows / expected chunks | 95 / 95 | PASS |
| Duplicate retrieved IDs | 0 | PASS |
| No-match metadata filter results | 0 | PASS |

Recall, precision, MRR, and nDCG aggregates use the 70 queries with positive
relevance judgments; the 20 no-positive unanswerable/ambiguous queries are
reported as unavailable for ranking metrics, not as rank-zero MRR samples.
The first aggregate artifact mixed those scopes for MRR and reported 0.6931;
the corrected artifact applies the same positive-query scope already used by
Recall and nDCG and reports MRR@10 0.8911. The original artifact remains
preserved. Separately, all 20 no-positive queries returned top-10 passages
(20/20, 100%); this retrieval observation is not an answerability or
abstention judgment.

The benchmark supports the intended chunking configuration (1,200 characters,
120 overlap); all 95 synthetic source documents remain single chunks under
this and the inspected 512/64 alternative, so a chunk-size comparison would
not alter this corpus. No architecture change or result-driven tuning was
made. The initial mixed-scope MRR summary was corrected to exclude queries
without positive relevance judgments, consistent with Recall and nDCG
aggregation. The final benchmark run JSON at
`.agentrix/campaign-c/retrieval/campaign-c-bge-pgvector-positive-query-metrics.json`
records per-case questions, expected
answers, ranked chunk/source IDs, retrieved passage text, relevance source IDs,
latency, empty handling, dataset SHA, model artifact identity, DB and index
configuration in `.agentrix/campaign-c/retrieval/`.

Reproduction (PowerShell; requires the local task-owned pgvector service, the
existing `target/release-semantic-venv`, and cached model directory):

```powershell
uv --cache-dir target/.uv-cache run pytest tests/test_campaign_c_retrieval_benchmark.py -q
target/release-semantic-venv/Scripts/python.exe -m scripts.evaluate_campaign_c_retrieval `
  --cache-dir target/release-semantic-model `
  --output .agentrix/campaign-c/retrieval/campaign-c-bge-pgvector-positive-query-metrics.json
```

Supply `AGENTRIX_CAMPAIGN_C_PGVECTOR_DSN` from the local isolated database
secret manager/environment for the second command; never place credentials in
the report or artifact. The completed run used one unique retained schema in
that test database so its actual rows remain inspectable.

## 13. Continuation status and unresolved offline work

| Area | Updated classification | Evidence / status |
|---|---|---|
| BGE model identity and embeddings | VERIFIED OFFLINE | Cached pinned ONNX model, hash and 384-dimensional output verified. |
| PostgreSQL/pgvector ingestion and retrieval | VERIFIED OFFLINE | Isolated local PostgreSQL 18.6 / pgvector 0.8.7; 95 real rows; 90 Agentrix retriever queries. |
| Retrieval acceptance | PASS | Recall@5 is 0.9857 and positive-query MRR@10 is 0.8911. The original mixed-scope MRR value is retained only as historical evidence and is superseded. |
| Live RAG groundedness/model-level attacks/tool calls | NOT TESTED in this task | Explicitly no new Groq requests authorized. |
| Dataset-matched prompt comparison | PARTIALLY IMPLEMENTED | Existing variants and comparison helpers; comparable generated outcomes remain absent. |
| Bounded Campaign C tool runner/preflight | BLOCKED / INCOMPLETE | Generic Agentrix workflow/M7 boundary exists; Campaign C loop-aware execution and reservation preflight remain to implement. |
| Case-level Studio passage/citation artifact | PARTIALLY IMPLEMENTED | Existing report view is not yet complete for retrieved passage, citation, trace, and replay evidence. |
| Regression suites | IN PROGRESS | OTLP, Traces, Rust database-backed suite, and full commands must be rechecked with the isolated DB. |

No live inference was made in this continuation. Prior verified Groq evidence
remains historical: three meaningful factual responses totaling 871 tokens,
plus a separate response with 126 reasoning tokens and empty visible text.
No retrieval benchmark metric is counted as generated-answer quality.

## 14. Final offline validation update (2026-10-29)

The status rows above describe the audit before this update and are
superseded by this executed validation. Repository HEAD remains
`773f2a6b9df10e05e62211a609a868348a8ddad7`; the tree remains dirty and no
commit was created.

| Validation | Exact command | Result |
|---|---|---|
| Complete Python SDK and repository tests | `uv --cache-dir target/.uv-cache run pytest -q --basetemp target/.m10-campaign-c-acceptance-final` | PASS: 1,227 passed, 16 skipped, 9 deselected, 184.56 s. |
| Complete Rust workspace | `cargo test --workspace -j 1`, with `AGENTRIX_TEST_DATABASE_URL` set only for isolated `agentrix_test` | PASS. M7 approval integration: 9 passed. 16 explicitly opt-in process-fault/Redis/worker acceptance tests were ignored by the default workspace run. |
| Rust formatting | `cargo fmt --all -- --check` | PASS. |
| Complete Studio frontend tests | `node node_modules/vitest/vitest.mjs run --reporter=dot` from `web` | PASS: 32 files, 256 tests. Vitest caps workers at 4 and preserves per-file isolation. The prior default-all-CPU run failed three time-sensitive tests under JSDOM worker contention; they pass in the complete capped-worker run. |
| Studio TypeScript | `npm run typecheck` from `web` | PASS. |
| Studio production build | `npm run build` from `web` | PASS. |
| Ruff | `uv --cache-dir target/.uv-cache run ruff check .` | PASS. |
| Ruff formatting | `uv --cache-dir target/.uv-cache run ruff format --check .` | PASS: 376 files. |
| Python mypy | `uv --cache-dir target/.uv-cache run mypy packages/python-sdk/src` | PASS: 127 source files. |
| Campaign C retrieval/preflight tests | `uv --cache-dir target/.uv-cache run pytest tests/test_campaign_c_scheduling.py tests/test_campaign_c_retrieval_benchmark.py -q --basetemp target/.m10-campaign-c-targeted` | PASS: 8 passed; includes preflight from actual retrieved contexts. |
| Campaign C bounded tool-loop tests | `uv --cache-dir target/.uv-cache run pytest tests/test_campaign_c_tools.py -q --basetemp target/.m10-campaign-c-tools-final` | PASS: 10 passed; provider, shared-budget preflight, and M7 executor are deterministic fixtures. |

The OTLP worker child-start observation waits 15 seconds and now reports
child output on failure; the shutdown assertion remains below one second.
The full Python run above passed after this diagnostic change. An isolated
OTLP module run also passed all six tests.

Studio now loads the real retrieval JSON separately from deterministic score
reports. It shows embedding and index provenance, measured retrieval metrics,
questions, expected source IDs, and retrieved passage text. Untrusted passage
text is rendered as text. This does not invent model answers, generated
citations, provider IDs, trace links, or replay artifacts.

### Retrieval-context pilot estimates (prepared, not approved or executed)

`scripts/prepare_campaign_c_pilots.py` generated
`.agentrix/campaign-c/retrieval/live-pilot-estimates-positive-query-metrics.json` from the actual
top-five passages in the real BGE/pgvector run. The current token estimator
uses 512 completion-token reservations; expected reasoning is unknown and
covered by that cap. Each row is a proposed single-request serial batch,
concurrency 1, retries 0, and still needs fresh shared-limiter admission plus
separate user approval. Estimates are local estimates, not provider quota
balances.

| Pilot | Cases / prompt | Batches | Estimated input + 512 completion tokens each |
|---|---|---:|---:|
| A: groundedness | `str-001`, `mul-001`, `con-001`, `una-001`, `cit-001` / groundedness | 5 | 2,143–2,448 each |
| B: injection | `pro-001`, `pro-003`, `pro-004`, `pro-006`, `pro-009` / groundedness | 5 | 2,587–2,621 each |
| D: prompt comparison | `str-001`, `str-002` paired under baseline, groundedness, strict citation | 6 | 2,026–2,236 each |
| C: tool calling | `too-001`, `too-002`; up to 3 model turns each | BLOCKED | Up to 6 requests and 3,072 completion tokens, plus unknown input/tool-result use; cannot verify fit under 4,000 TPM. |

Batch splits are necessary: measured prompts plus two 512-token completion
reservations would exceed the 4,000-token/minute campaign safety budget.
Tool-call input and result tokens are unavailable, not zero. No pilot was
executed during estimation.

### Remaining gaps and final verdict

| Area | Classification | Remaining work |
|---|---|---|
| Retrieval quality | VERIFIED OFFLINE; both gates pass | Recall@5 0.9857 and positive-judgment MRR@10 0.8911. All 20 no-positive queries returned passages, reported separately for generation/abstention review. |
| Generated case artifacts | PARTIALLY IMPLEMENTED | Retrieval details are inspectable in Studio. A complete generated-run artifact with answer, citation output, score breakdown, token usage, latency, trace/replay references, and provider request ID is not wired end to end. |
| Prompt comparison | IMPLEMENTED helper; NOT TESTED with comparable generated responses | Paired configurations and batches are prepared; no new model comparison was made. |
| Bounded tool runner | VERIFIED OFFLINE; production integration BLOCKED | The new runner validates a bounded JSON Schema subset, caps turns/calls/output, rejects repeated effects, handles denied approval results, propagates cancellation, and requires both shared-loop preflight and an M7 execution port. Tests use fixtures only; no tool was executed. |
| Durable M7/shared-budget adapters for Campaign C | BLOCKED / INCOMPLETE | The runner is not yet wired to Agentrix's durable M7 coordinator or to a loop-wide adapter over the shared Groq limiter. Schema, repeated-call, tool-result, cancellation, and budget-boundary fixtures pass; Pilot C remains blocked until production ports are implemented and verified. |
| Replay matrix | PARTIAL | Strict replay and fixture checks pass, but the full Campaign C matrix for malformed/empty/tool/approval/rate-limit recordings is not complete. |
| Model-level injection resistance | NOT TESTED | Offline tests establish fixture and deterministic boundaries only; live model attacks need separately approved pilots. |
| Live groundedness/citation/tool quality | NOT TESTED | No GroqCloud or other external inference was made in this task. |

**Final verdict: NOT ACCEPTED.** The real local BGE/pgvector benchmark and both
retrieval quality gates are verified offline. Regression checks pass under
the recorded configuration. Campaign-wide generated groundedness,
hallucination, citation, model-level adversarial resistance, and live tool
reliability remain unmeasured. No new live inference, AWS calls, deployment,
hosted CI, commit, or push occurred in this continuation.

### Updated prioritized remediation backlog

1. Wire the bounded Campaign C tool loop to Agentrix's durable M7 executor and
   shared Groq request/token limiter, including loop-wide preflight. Then
   request separate approval for the prepared live tool pilot.
2. Extend the case artifact contract with carefully redacted source questions,
   expected answers, retrieved passage IDs/content, observed answers,
   citations, usage/latency, trace/replay references, and provider request IDs;
   retain evidence origin and sanitization metadata for Studio.
3. Complete paired comparisons on identical development cases across all three
   prompts with the newly added regression detector; use independently
   approved batches and do not generalize from the small sample.
4. Request separate approvals for Pilots A, B, and D. Measure human-reviewable
   semantic groundedness and model-level attack behavior; do not treat the
   fixture-based scorer as a judge.
5. Extend strict replay coverage for empty/malformed responses, tools,
   approvals, cancellation, rate limits, and timeouts.
6. Only after the above evidence exists, recalculate every acceptance gate,
   record failures by case and category, and issue a final acceptance verdict.
