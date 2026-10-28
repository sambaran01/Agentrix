# AWS Bedrock integration — separate milestone (proposed M9)

## Audit and scope

The repository already defines M8 as live integration, end-to-end verification,
and release hardening. This plan does not rename, replace, or update M8. The
roadmap will track this separately as the AWS Bedrock integration (proposed M9).

The existing `ModelProvider` protocol, bounded `ModelRequest`/`ModelResponse`,
provider capability negotiation, Studio provider bindings, embedding profile,
RAG, evaluation/comparison, fault injection, recording schema v4 and strict
replay are the extension points. AWS SDKs remain optional. No AWS call is
authorized by this plan; provider tests must inject fake clients/transports.
The current checkout is `main` at the revision recorded in the acceptance
report, with pre-existing untracked `.agentrix/` local artifacts that must be
preserved.

AWS documentation audit (2026-10-28): the `bedrock-runtime` SDK exposes
Converse, ConverseStream, InvokeModel and InvokeModelWithResponseStream. The
Converse family covers models that implement Bedrock's message interface;
InvokeModel has broader model coverage but each model family has its own body
schema. The Bedrock control plane's `GetFoundationModelAvailability` can report
region, entitlement, authorization, and agreement state for supported base
models. These checks require AWS calls and are not run without explicit
authorization. See the official AWS links in `docs/BEDROCK_ARCHITECTURE.md`.

## Architecture decisions

- Reuse the existing managed-provider and embedding contracts; do not add a
  second provider registry.
- Keep the `boto3` client optional and lazy. Run synchronous SDK operations in
  a worker thread with botocore connect/read timeout and retry bounds so the
  Agentrix event loop is not blocked. Cancellation stops awaiting promptly but
  cannot guarantee an in-flight boto3 HTTP request itself is cancelled.
- Select invocation APIs using a bounded, explicit model-capability descriptor
  and curated known model-family registry. `auto` may use Converse only for
  models explicitly known to support it, and may use an implemented family
  InvokeModel adapter only when its payload schema is known. Unknown/unsupported
  configurations fail closed. Never retry a request through a different API
  after an invocation error.
- Treat Converse tool and JSON-schema support as model/API capabilities, not a
  universal guarantee. Streaming is an explicit capability; only the
  ConverseStream path is included initially. InvokeModel streaming is deferred
  unless a concrete adapter can preserve the same bounded event contract.
- Bedrock embedding model and vector dimension are an immutable embedding
  profile. Default Titan Text Embeddings V2 has 1,024 dimensions; explicitly
  configured 512/256 dimensions must validate against the actual response and
  vector schema.
- AWS account/region/model availability and real inference require explicit
  approval. No credentials are read into outputs, records, or browser payloads.

## File ownership and sequential phases

| Phase | Owner | Main paths | Acceptance |
|---|---|---|---|
| 1. Bedrock chat provider contract | Provider agent | `managed/bedrock.py`, `tests/test_bedrock_provider.py` | Injected-client Converse/stream and supported family Invoke tests; tool history/results; structured output; metadata/usage; safe error taxonomy; timeout and cancellation; unknown capability rejection. |
| 2. Bedrock embeddings | Embedding agent | `integrations/bedrock_embeddings.py`, `tests/test_bedrock_embeddings.py` | Titan V2 single/batch calls, profile identity, dimension and malformed/error coverage, injected client, no secret persistence. |
| 3. SDK and harness integration | Root | `managed/__init__.py`, package exports, `rag/embeddings.py`, registry/config, recording/replay/evaluation tests, Python package metadata | Explicit registry selection; optional import; deterministic recording/replay uses no AWS client/network; model comparison and simulation can use provider. |
| 4. Studio provider surface | Root + frontend agent | `studio/providers.py`, settings/service/contracts, `web/src/features/providers/**`, shared API contract/tests | Region/profile/model/capability metadata; credential presence without values; separate local credentials, AWS availability, endpoint/invocation status; no action on page load; explicit gated test action. |
| 5. Local service and workflow acceptance | Root + infrastructure agent | Existing `scripts/run_m8_local_acceptance.ps1`, bounded new acceptance tests/scripts only if needed; no M7 files | Run coordinator/workers/Postgres/Redis/frontend only via owned isolated resources; execute a real local durable workflow; mocked Bedrock call records/replays offline with zero AWS calls; browser smoke uses real local API. |
| 6. Docs, CI/package, security | Root + read-only reviewer | `docs/BEDROCK_*`, README, roadmap, CI only if needed, packaging/audit evidence | Install/profile guidance and reproducible commands; optional SDK extra; focused and full feasible checks; credential/redaction/IAM/network audit; exact release blockers documented. |

Phases 1 and 2 are independent and run in parallel. Phase 4 can begin after the
Studio model contract is fixed. Phase 3 integrates the new adapters after their
public constructor/capability APIs are reviewed. Phases 5 and 6 follow the
integrated test run. M7 sources and migrations are owned by no phase and must
not change.

## Verification gates

1. Focused provider and embedding contract tests pass with injected AWS clients.
2. Existing provider, recording/replay, registry, RAG, evaluation, simulation,
   Studio and frontend suites remain green.
3. The strict-replay test proves the Bedrock client is not invoked while
   replaying.
4. Bedrock is visible in Studio without a key/profile value or page-load
   invocation. Endpoint/model invocation test remains gated and user-triggered.
5. Local coordinator/worker/browser acceptance uses only task-owned loopback
   services, never shared M7 preview services.
6. Ruff, mypy, package build/install, Rust fmt/Clippy/tests/build, frontend
   typecheck/lint/tests/build, and `git diff --check` are run where environment
   permits; every failure/skip is recorded with reason.
7. No live AWS identity, availability, model, or embedding calls are made
   without explicit user authorization. The acceptance report separates
   implemented, mocked/local verified, live AWS verified, blocked, and
   unsupported capabilities.

## Deferred/blocked unless separately authorized

- Live `GetCallerIdentity`, Bedrock account/region availability checks, and all
  model/embedding invocations.
- AWS infrastructure provisioning or deployment.
- Automatic model access activation or paid model inference.
- Arbitrary provider-specific InvokeModel schemas without implementation and
  contract tests.
- InvokeModel response streaming where no adapter exists.
- Exact cancellation of an HTTP request already executing in boto3's worker
  thread.
