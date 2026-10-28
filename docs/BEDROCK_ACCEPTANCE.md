# AWS Bedrock integration acceptance

**Date:** 2026-10-28
**Status:** Provider implementation and offline acceptance verified; full-stack
local acceptance is blocked by this environment; live AWS acceptance is pending
explicit authorization and model configuration.

This report distinguishes mocked SDK evidence from real AWS and real local
infrastructure evidence. No AWS identity lookup, Bedrock inference, AWS
deployment, model download, commit, or push was performed.

Subsequent verification recovered disposable native PostgreSQL and installed safe
optional extras. The full Rust workspace and 1,007 Python tests (including real
coordinator/worker processes) passed. See [full-system follow-up](FULL_SYSTEM_ACCEPTANCE.md)
for the newer environment evidence; live AWS acceptance remains pending.

## Revision and worktree

- **HEAD:** `07be472471553bbd9921b309e8bc2e963edd7e8b`
- **Worktree:** dirty with uncommitted Bedrock integration and documentation
  changes. A pre-existing untracked `.agentrix/` directory was left untouched.
- **M7:** no M7 policy/approval implementation files were changed. Roadmap M8
  remains defined and in progress; this Bedrock scope is tracked separately as
  M9.
- `git diff --check` passed. No commit or push was made.

## Implementation status

| Capability | Status | Evidence and boundary |
|---|---|---|
| Managed Bedrock chat provider | **Implemented; mock verified** | Uses the existing `ModelProvider`/`ModelResponse` contracts, lazy optional boto3, bounded worker-thread calls, explicit capabilities, safe errors, usage/latency/request metadata, and normal AWS credential resolution. |
| Converse | **Implemented; mock verified** | Explicit model capability selection; supports normalized messages, system instructions, tool-use/tool-result blocks, structured output only when declared, usage, finish reason, and request ID where returned. |
| ConverseStream | **Implemented; mock verified** | Emits normalized text/tool deltas only for declared streaming support. Partial tool arguments remain unexecuted strings. Cancellation closes the stream, but cannot stop boto3 work already executing in its thread. |
| InvokeModel | **Implemented for explicit schemas** | Tested Titan Text and Anthropic Messages request/response families. Unknown families fail explicitly; API errors do not trigger fallback. `InvokeModelWithResponseStream` and bidirectional streaming are unsupported. |
| Capability registry | **Implemented; local tests pass** | Conservative family metadata and explicit per-model descriptors. Model availability remains account/region-specific and is not inferred from the catalog. |
| Bedrock embeddings | **Implemented; mock verified** | Titan Text Embeddings V2, dimensions 256/512/1024, stable provider/model/dimension profile, bounded sequential `inputText` requests, and vector validation. No real vector index was exercised. |
| Recording and strict replay | **Mock verified** | A managed Bedrock call recorded once and strict replay completed with the fake provider call count unchanged at one. The artifact retained normalized response/request metadata and omitted a secret sentinel. This made zero AWS calls. |
| Multi-model comparison | **Mock verified** | A Bedrock fake ran the same sample for two trials: 2 expected/attempted calls and 12 observed tokens total. With no sample assertions, task pass rate was correctly unavailable. This is contract evidence, not model-quality evidence. |
| Studio Models & Providers | **API/component tests pass; browser blocked** | Bedrock metadata is passive; availability and invocation are separate explicit actions. Credential values and inference profile identifiers are not returned. Named-profile regions and standalone embedding configuration are surfaced. Unknown role credential state allows explicit checks; known-missing credentials remain blocked. Availability checks are hidden until a chat model is configured. Page and API could not be reached from the browser sandbox. |
| Semantic RAG and groundedness | **Live acceptance blocked** | Bedrock embedding profile selection and adapter contracts pass. No Bedrock vectors were generated and no live index/retrieval/answer/groundedness measurement was performed. |
| Full coordinator/worker workflow | **Blocked** | No disposable PostgreSQL/pgvector + Redis stack could be brought up; no real coordinator workflow or persisted trace was executed. |

The implementation intentionally does not claim that every Bedrock model
supports the same API or features. AWS documents model-specific API support in
its [compatibility matrix](https://docs.aws.amazon.com/bedrock/latest/userguide/models-api-compatibility.html).

## Local infrastructure and browser evidence

| Service | Observed status |
|---|---|
| Docker | CLI installed, but `docker info` failed because `npipe:////./pipe/dockerDesktopLinuxEngine` was absent. The `pgvector/pgvector:pg18-trixie` image was not available through the Docker engine. |
| PostgreSQL | PostgreSQL 18 binaries are installed. `pg_isready -h 127.0.0.1 -p 5432` reported no response. Two isolated `initdb` attempts stalled during default configuration for over 90 seconds before a server started; the incomplete repository `target` cluster was stopped/removed. No unrelated database was changed. |
| pgvector | `C:\Program Files\PostgreSQL\18\share\extension\vector.control` is absent. |
| Redis | `redis-server` is not installed; no Redis service was started. |
| Rust coordinator and workers | Not started because no isolated database was available for durable execution. |
| Python Studio | The loopback serve command was launched on port 8765 with live provider calls disabled; health/API readiness could not be verified through the restricted loopback socket. The process was stopped. |
| Vite frontend | Vite reported ready at `http://127.0.0.1:5173/`. The isolated in-app browser returned `ERR_CONNECTION_TIMED_OUT` for both `127.0.0.1` and `localhost`; the process was stopped. No DOM, network, screenshot, or browser interaction evidence was captured. |
| Qdrant/Ollama | Not started. `qdrant-client` is absent. No local model download was attempted. |

As a result, these real-service scenarios remain unverified: persisted
coordinator workflow execution, worker registration/health, refreshed trace
inspection, Studio API connectivity, browser workflows, and PostgreSQL-backed
RAG. Their absence is an environment blocker, not a passing test.

## AWS configuration and live tests

Local, non-network configuration inspection reported **AWS credential
configuration present**, but this proves neither validity nor permissions. No
credential values were read into output or recorded. At inspection time,
`AGENTRIX_BEDROCK_MODEL` and an explicit Bedrock region were not configured.
Account identity, entitlements, model availability, IAM permissions, and
current pricing were not checked.

| Live test | Status |
|---|---|
| `sts:GetCallerIdentity` | **Not run** — external AWS access was not authorized. |
| Bedrock generation/streaming/tool calls | **Not run** — no model/region configured and no live-call authorization. |
| Bedrock embeddings and semantic RAG | **Not run** — no live-call authorization or vector infrastructure. |
| Live usage, latency, token charges | **Unavailable** — there were zero AWS model requests; no cost was incurred by this run. |

To prepare a future bounded test without putting keys in source or chat, use
the AWS CLI's existing profile/role chain and set only the model and region in
the local process:

```powershell
$env:AGENTRIX_BEDROCK_MODEL = "<approved-model-or-inference-profile-id>"
$env:AGENTRIX_BEDROCK_REGION = "<approved-region>"
```

Before any AWS request, obtain explicit approval for the identity check and
exactly bounded model call. `--allow-live-provider-calls` is a server opt-in;
the browser action requires a separate explicit confirmation. See
[configuration](BEDROCK_CONFIGURATION.md).

## Verification results

### Python

- Full suite, after final Bedrock changes: **836 passed, 56 skipped, 9
  deselected** (`pytest -q -ra`). The 9 deselected tests are excluded by the
  repository default `-m 'not live'`. On this Windows host, the sandbox blocks
  asyncio's loopback `socket.socketpair()` fallback, so the full suite was run
  outside the restricted sandbox. The isolated CLI acceptance test then passed
  (1 passed in 0.84s). Skips include missing optional OpenAI,
  Gemini, Qdrant, LangChain/LangGraph, OpenTelemetry/gRPC, pgvector and
  disposable-PostgreSQL dependencies/services.
- Bedrock provider/embedding/configuration/recording/replay/Studio/API and
  browser-launcher tests: **124 passed**.
- `ruff check .`: passed.
- `ruff format --check .`: passed, 284 files already formatted.
- Mypy for the four changed Bedrock/provider/Studio modules: passed.
- Full `mypy packages/python-sdk/src`: **blocked**, 9 diagnostics in 3 existing
  optional-integration files because OpenTelemetry SDK/exporter, `langchain_core`
  and `langgraph` packages are absent. No Bedrock module diagnostic remained.
- `agentrix --help`: passed.
- Python wheel and sdist: built offline after the final changes. The wheel was
  installed to isolated `target/m9-install-final` with `--no-deps`; import,
  Bedrock provider import, and optional `bedrock` metadata checks passed. This
  is not a clean dependency installation and does not verify boto3 runtime
  behavior.

### Rust

- `cargo fmt --all -- --check`: passed.
- `cargo clippy --workspace --all-targets -- -D warnings`: passed.
- `cargo build --workspace`: passed.
- `cargo test --workspace --lib --quiet`: **46 passed**.
- `cargo test --workspace --quiet`: **not passed**. It stopped in the
  database-backed `approval_integration` target: 9 tests require
  `AGENTRIX_TEST_DATABASE_URL`; the variable was intentionally unset because no
  isolated PostgreSQL was ready. Coordinator library tests ran first and passed
  39/39. Remaining integration targets did not run in that command.

### Frontend and dependency checks

- `npm run test -- --run --maxWorkers=1`: **247 passed across 30 files**.
  An earlier concurrent test/typecheck/lint run had three failures: trace navigation
  did not reach its expected page and the provider/simulation tests exceeded their
  5-second test timeout. The serial rerun passed all 247 tests.
- `npm run typecheck`: passed.
- `npm run lint`: passed.
- `npm run build`: passed. Largest emitted JavaScript chunks were
  `overview-page` 407.77 kB raw / 118.16 kB gzip and `index` 338.24 kB raw /
  104.13 kB gzip; evaluation code is split into a 50.76 kB chunk. Vite emitted
  no oversized-chunk warning in this run. The historical ~942 kB report was
  not rebuilt as a same-revision baseline, so it is not treated as a measured
  before/after comparison.
- `npm audit --offline --json`: reported 0 cached vulnerabilities across 303
  dependencies. Offline mode did not refresh the registry advisory database.
- `uv audit --locked`: **blocked**. OSV batch requests failed after retries
  with a DNS resolution error (`api.osv.dev`). The repository's prior M4/M8
  security record lists four unresolved Chroma advisories:
  `CVE-2026-45829`, `CVE-2026-45830`, `CVE-2026-45833`, and
  `CVE-2026-45831`. This run did not re-verify their current upstream status;
  no advisory was suppressed or risk-accepted.
- GitHub-hosted CI was not run; workflow changes are only locally reviewed.

## Security review and remediation

An independent review found and the implementation fixed:

1. SDK-owned Bedrock clients now set
   `ignore_configured_endpoint_urls=True`; ambient AWS environment/profile
   endpoint overrides cannot silently route signed prompts elsewhere. Tests
   cover global and Bedrock-specific override variables. There is no custom
   endpoint option; tests inject clients.
2. Studio omits a configured Bedrock model ID if it matches a known AWS
   credential value from environment variables, including the container
   authorization token. Sentinel tests cover access, secret, session, bearer,
   legacy security, and container authorization token variables. These values
   are compared in memory and are not emitted.
3. Review also found incomplete Studio metadata for ConverseStream, regions
   resolved from AWS profiles, and Bedrock embeddings configured independently
   of a chat model. Those cases now have regression coverage. An availability
   action is not offered until a chat model is configured. Role-based credential
   chains that cannot be safely inspected remain `unknown`; explicit checks are
   available when a region is known, while model comparison remains ineligible
   until credential presence is confirmed.

AWS documents that endpoint URL overrides can be configured globally or per
service and that `ignore_configured_endpoint_urls` disables those configured
overrides; it also documents the container authorization token as a credential
provider input. See the AWS [endpoint configuration reference](https://docs.aws.amazon.com/sdkref/latest/guide/feature-ss-endpoints.html)
and [container credential provider reference](https://docs.aws.amazon.com/sdkref/latest/guide/feature-container-credentials.html).

No M7 approval/policy behavior was changed. Provider prompts and credentials
were not logged, no raw AWS messages were exposed, and no secret was included
in recordings. Mock tests cannot establish IAM security, real endpoint behavior,
or AWS-side retention controls.

## Release blockers and deferred verification

The M9 implementation is present, but **the acceptance milestone is not
complete** until the following evidence is available:

1. A working isolated PostgreSQL/pgvector and Redis environment; run workspace
   Rust and coordinator/worker process acceptance against it.
2. Browser access to the loopback Studio and Vite servers; verify provider
   metadata/API actions, trace/debugger, workflows, simulations, replay,
   evaluations, and workers in the real browser.
3. Install the Bedrock extra in the intended environment and verify boto3
   client construction from the declared minimum-version dependency.
4. Explicit AWS authorization plus an approved model ID and region for a bounded
   STS identity check and model invocation. Then measure real output, usage,
   latency and costs; run embeddings/RAG only if the selected account/model and
   vector infrastructure support them.
5. Re-run online Python dependency audit when OSV DNS is available; resolve or
   explicitly review existing Chroma advisories. Run hosted CI before any
   release claim.

RAG retrieval metrics, groundedness, Bedrock-backed Simulation Lab runs,
coordinator-driven Bedrock workflows, browser API connectivity, and live AWS
model quality/latency/cost are **not measured here**. The deterministic fake
comparison result and fake recorded response must not be interpreted as real
model quality or service acceptance.

## Reproduction commands

```powershell
# Offline provider and Studio contracts
.\.venv\Scripts\pytest.exe -q tests\test_bedrock_provider.py tests\test_bedrock_embeddings.py tests\test_bedrock_embedding_configuration.py tests\test_bedrock_recording_replay.py tests\test_studio_bedrock.py tests\test_studio_api.py

# Python checks
.\.venv\Scripts\pytest.exe -q -ra
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe packages\python-sdk\src

# Rust checks (full workspace tests require a disposable loopback database)
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo build --workspace

# Frontend checks
cd web
npm run test -- --run
npm run typecheck
npm run lint
npm run build
```

For startup and provider setup details, see [Bedrock configuration](BEDROCK_CONFIGURATION.md)
and the existing [M8 local acceptance runner](../scripts/run_m8_local_acceptance.ps1).
