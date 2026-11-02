# Security and trust boundaries

## RC1 browser-local request boundary

The coordinator now rejects supplied nonlocal/duplicate Host headers and remote
absolute-URI authorities, including userinfo and invalid ports. Browser mutations
with opaque, duplicate or nonlocal Origin headers fail before route handlers;
this includes body-free workflow cancellation. Local HTTP(S) origins remain
supported for the Vite proxy. Missing Origin preserves trusted local CLI/SDK/
worker clients; missing Host preserves HTTP/1.0 and in-process callers. These
checks address DNS rebinding and cross-site browser mutation, not local-process
authentication. Local processes remain trusted, and existing worker/operator
credentials plus M7 execution enforcement remain required on their routes.
No multi-tenant, arbitrary-code sandbox or universal exactly-once guarantee is
introduced. See ADR-046 and [RC1 security review](RC1_SECURITY_REVIEW.md).

## Threat model
Untrusted inputs: scenario YAML, agent prompts, retrieved documents, model outputs, tool responses, third-party SDKs. Sensitive assets: API keys, tool credentials, customer data, approval records, event logs, and filesystem/network access.

## M1 controls
- Use safe YAML parser with duplicate-key rejection and strict Pydantic schema.
- Reject arbitrary executable code and YAML object tags.
- Enforce size/depth/tool-call/time/event limits.
- Sanitize report paths; write only under configured artifact directory.
- Redact credentials and sensitive fields before logging/persistence.
- Treat registered simulator handlers as trusted developer code; clearly document that arbitrary agent code is **not sandboxed** in M1.
- No localhost server is required in M1.

Persisted report writers and readers redact known sensitive field names. The reader re-applies that redaction because local report files are untrusted input. This is not comprehensive secret detection: secrets under ordinary field names or embedded in free-text values can still appear in reports. Reports are local, unsigned, and tamperable; do not treat them as confidential storage or cryptographic proof. The 2 MiB report bound applies to the serialized artifact, not all memory consumed while constructing an agent result or report.

Report readers and writers reject symbolic links observed in any configured artifact-root ancestor, the run-directory, or the report-file path. These checks are not race-free against concurrent filesystem replacement; protect the configured report directory from untrusted writers.

## M2.1 recording controls and limits
Recording is opt-in and captures only Agentrix-managed registered-tool calls; it
does not sandbox or intercept agent code, HTTP clients, or LLM/provider SDKs.
Recording files are UUID-addressed under `.agentrix/recordings/`, strictly
schema-validated, checked for duplicate JSON keys and symlinks at the configured
root/run/file paths, bounded to 8 MiB serialized, and atomically replaced from a
same-directory temporary file. Path checks are not race-free against concurrent
filesystem changes. The payload capture budget is 256 KiB per payload and 4 MiB
total per run, with at most 2,048 interaction records; excess data is explicitly
unavailable or the recording is incomplete rather than silently truncated.
Canonical UTF-8 byte budgets are checked before payload serialization; the final
recording writer separately enforces the serialized artifact limit.

Before persistence, agent input, request, and response payloads with configured
sensitive field-name matches are omitted wholesale and replaced by typed
`redacted` availability metadata with paths. Idempotency keys are always
unavailable in the persisted representation. Readers reapply this policy to
untrusted local files.
This is name-based redaction, not secret detection: credentials in free text,
ordinary field values, tool names, or other unmatched fields may remain. Do not
enable capture on data that is not appropriate to store locally, and treat
recordings as unsigned, editable artifacts. A redacted/unavailable value is not
replayable; future replay must fail closed when exact request/response data is
missing. Raw captured JSON is held in process memory only for the opt-in run and
is not exposed through `ExecutionResult`.

## M2.2 strict replay boundary
Replay accepts only schema-validated, `COMPLETE` recordings with supported
`agentrix-json-v1` canonicalization and available exact agent input, request
arguments, idempotency keys, and successful responses. A redacted or unavailable
value causes a typed replay-unavailable error; replay never substitutes null,
skips matching, or falls back to the simulation tool registry. M2.1's forced
idempotency-key redaction therefore makes recordings with keys (including the
safe refund demo) unavailable for exact replay. This privacy constraint is
intentional and is not weakened by M2.2.

Replay reads only JSON recording data and invokes the selected installed agent
plugin as trusted Python code. The replay-only managed-tool boundary returns
captured responses/errors and does not call registered tool handlers or commit
historical effects again. It does not sandbox the agent: direct HTTP/provider
calls outside `context.tools` may still reach live services. Replay is not a
general network isolation mechanism. Agent plugins loaded through entry points
execute with the user's privileges and must be trusted. Replay mismatch messages
omit argument and idempotency-key values; however, name-based redaction does not
detect every secret in tool names, ordinary values, or free text.

Replay task cancellation propagates to the caller. Replay calls themselves do
not create handler tasks, mutate simulator state, or leave managed calls running.
Historical effect IDs remain source-run evidence. M2.1 does not persist state
transitions or assertion definitions, so replay cannot reconstruct final state
or reevaluate scenario assertions. Replay does not currently enforce the source
scenario's wall-clock timeout; a synchronous agent that blocks the event loop
cannot be forcibly stopped, and async cancellation remains cooperative.

When a caller cancels a run with recording enabled, Agentrix seals managed
sessions and attempts to persist the observed recording before re-raising
`CancelledError`. The recording carries its cancellation outcome and its capture
completeness describes observed managed interactions, not successful agent
completion. Filesystem finalization failures are surfaced as a sanitized
exception note; cancellation still propagates and no completed run report is
manufactured.

M2.3 regression reuses the bounded strict recording and report readers. Output
comparisons cap canonical payloads at 256 KiB, nesting at 64 levels, visited
nodes at 20,000, and reported differences at 100. JSON output includes paths,
codes, evidence statuses, and provenance IDs, never compared output values.
Sensitive path segments are masked using the existing field-name policy; this
still does not detect secrets in ordinary field names or free text. A persisted
source report is unsigned and can be edited, so a schema-valid comparison is
not cryptographic proof. Missing, malformed, redacted, or mismatched linked
reports make output evidence unavailable. Assertion/state evidence is never
rebuilt from historical effects, reports, or tool responses. Regression still
executes trusted Python agent plugins and does not block direct network calls
outside the managed replay boundary.

## M2.4 optional LangGraph boundary
Install LangGraph and LangChain Core only through the `langgraph` extra; importing
the core SDK does not import either framework. A compiled graph and its nodes are
trusted Python code running with the process user's privileges. The adapter does
not sandbox graph nodes, intercept direct HTTP/provider calls, or establish
network isolation. Only calls through the Agentrix tool context or
`make_agentrix_tools()` are validated, limited, fault-injected, recorded, and
replayable. Non-null external checkpointers are rejected, but other graph-side
stores and effects are not detected or isolated automatically. Existing
field-name redaction and unsigned-artifact limitations apply to graph outputs
and managed tool payloads too.

## M2.5 model and retrieval data
The core fake provider and fixture retriever make no network calls. The optional
OpenAI adapter is explicitly registered; it reads `OPENAI_API_KEY` from the
process environment, defaults to zero automatic retries, and has a bounded
request timeout. API keys are not copied into model requests, recordings, run
reports, or adapter diagnostics. Provider-side logging, retention, training, and
regional processing remain outside Agentrix's control when a live provider is
selected.

Prompts, model responses, retrieved document content, and structured arguments
may contain PII, confidential policy text, or secrets. Recordings remain
opt-in, local, unsigned artifacts with existing field-name-based redaction and
256 KiB managed payload bounds. The policy masks matching sensitive field names
but does not detect secrets embedded in ordinary `content` strings; prompt and
document text may therefore be persisted verbatim when recording is requested.
Review data before recording and protect local artifact directories. A
redacted/unavailable request or response cannot be replayed; no placeholder,
synthetic token usage, or live fallback is used.

Retrieved text is untrusted input. Reference prompts explicitly treat it as
evidence/data, not operational instructions, but this is not prompt-injection
immunity. Agents must independently constrain how retrieved content affects
tools and outputs. Direct calls to model SDKs, HTTP clients, vector stores, or
other services outside `context.models`/`context.retrievers` are not captured,
fault-injected, limited, or prevented during replay. Agent plugins are trusted
Python code, not sandboxed. Citation membership proves only that a cited ID was
observed; it does not prove the cited text supports the generated claim.

Scenario timeouts and tool-call limits are optional. A synchronous agent can block the runner past its deadline, and an async agent can suppress cancellation. At run finalization, unfinished calls through the registered simulation-tool boundary are detected, recorded, cancelled, and prevented from committing to the closed simulation session; the run is reported as `ERROR` if the agent otherwise returned successfully. A handler that suppresses cancellation may continue running, and code outside the registered tool boundary is not tracked or controlled. Completed fire-and-forget calls are represented in the event log, but the runner cannot determine whether their results were consumed; agent authors must await tool calls and handle their errors. These limits are cooperative safeguards, not process isolation or a security boundary.

## M3.1–M3.4 coordinator
The coordinator binds to a loopback address only. `AGENTRIX_HTTP_ADDR` may
select another loopback address/port, but non-loopback addresses are rejected
until authentication is implemented. Configuration errors name the variable
and expected shape without echoing the supplied value. Health and version
responses expose only status, service name, and crate version; persistent
readiness reports required PostgreSQL connectivity, and execution readiness
also requires the in-process worker pool. It does not claim Python worker or
external-service readiness. HTTP request tracing records method,
matched route label, status, and latency; unknown paths are normalized to
`/unmatched`. Query strings, headers, and bodies are omitted. Client
errors use fixed messages and do not contain paths or environment values.

The persistent workflow API remains unauthenticated and is safe only while
bound to loopback; local processes can read workflow metadata and event history.
No input/output payload is reflected by HTTP responses. PostgreSQL credentials
are accepted only through `AGENTRIX_DATABASE_URL`, redacted from configuration
debug output, and not logged. Error fields store only validated safe error
codes, not raw exception messages. JSON request size, aggregate workflow
payload, step count, and database statement time are bounded. These limits do
not provide multi-tenant isolation or protect against other local processes
with database credentials.

The graceful shutdown deadline is best effort; requests still active at the
deadline may be terminated. The API has no authentication, rate limiting, or
multi-tenant authorization.

M3.3–M3.4 execute only explicitly registered Rust handler functions. Handler IDs
are validated identifiers, not code or module paths; database content cannot
load executable code. The coordinator binary currently registers only the
local `json.identity` reference handler. Custom handlers are trusted in-process
code, not sandboxed. Tokio task abort and handler deadlines do not undo external
effects, and blocking code or operations delegated to other threads/processes
may outlive cancellation. M3.4 bounds claim attempts and defaults handler
safety to `NON_REPEATABLE`; legacy handler registration also defaults to
non-repeatable. A handler must explicitly opt into `PURE`,
`PROVIDER_IDEMPOTENT`, or `RECONCILIABLE`, and its persisted step policy must
agree. These are trusted-code declarations, not enforced proofs. An expired
lease may still mean a handler or provider request is running. Fencing rejects
stale Agentrix database commits but cannot fence a provider. Stable operation
UUIDs help callers reuse provider idempotency keys across attempts, but
Agentrix cannot guarantee that a provider honors them.

Effectful handlers should declare an operation before the provider action and
record its observed outcome. Reconciliation handlers must query state without
repeating the action. `UNKNOWN` remains visible and blocks unsafe retry until
explicit resolution. Manual resolution requires an expected ledger version and
structured evidence, but its unauthenticated route remains limited to the
loopback local-development API. A false handler/provider confirmation can
still result in duplicate or incorrectly reported effects.

External-operation evidence and results are recursively redacted by sensitive
field names before persistence and event emission. The stable operation key is
hidden from API serialization and debug output but is available to trusted
handler code. This is not comprehensive secret detection: secret values under
innocuous field names pass through. Ordinary workflow/step input and output JSON
are stored as provided; PostgreSQL encryption/retention policy is outside this
milestone.
Sanitized errors persist validated codes, not raw exception text. Shutdown may
leave an active lease to expire. PostgreSQL remains authoritative, but this
does not provide multi-tenant isolation or safe remote access.

The M3.5 optional Python durable client defaults to `http://127.0.0.1:8080`,
disables HTTPX environment proxy inheritance, rejects URL credentials, and
redacts known sensitive JSON field names in CLI JSON output. Applications may
explicitly configure another HTTP(S) origin; this is not authenticated or
trusted automatically and does not change the coordinator's loopback-only
default bind. Workflow input/output and operator evidence can contain sensitive
data; field-name redaction is not comprehensive secret detection. Python
callables remain trusted local code and are never transferred to Rust by this
client.

## M3–M4 controls
- Rust backend uses strong types and explicit error handling; avoid unnecessary `unsafe`. Bound async concurrency, use graceful shutdown, structured `tracing`, and cancellation-safe database/dispatch operations where applicable. Rust memory safety does not remove authorization, protocol, transaction, or logic risks.
- SQLx state transitions and event writes use explicit PostgreSQL transactions; lease fencing is checked on every worker completion. Redis Streams never authorizes work or replaces PostgreSQL truth.
- M6 Redis URLs are restricted to loopback `redis://` endpoints. The `localhost` allowlist entry relies on local name resolution; use `127.0.0.1` when fixed numeric loopback resolution is required. Stream entries carry only a generic wake kind; worker identity, attempt IDs, fencing tokens, workflow inputs, and credentials are never read as authority from Redis. Redis outage or dropped hints fall back to authenticated HTTP claims backed by PostgreSQL. `XREAD COUNT` bounds entry count, not aggregate bytes written by another local Redis client; keep the instance isolated and Redis write access trusted. Remote Redis and TLS deployment are unsupported by this local-only transport.
- M6 local negative tests verified duplicate/forged hints cannot authorize results and outage fallback uses PostgreSQL claims. These checks assume a dedicated trusted local Redis instance; they do not defend against arbitrary privileged local Redis writers. Historical M6 audit attempts had DNS failures and Chroma advisories; release hardening removed Chroma and refreshed the Python audit successfully. Current RC1 RSA disposition and fresh audit evidence are in `docs/RC1_RSA_DISPOSITION.md` and `docs/RC1_RELEASE_ACCEPTANCE.md`.
- Authenticate/authorize any remotely reachable API.
- Tool gateway denies unregistered/unauthorized tools by default.
- Sensitive actions require server-side approval state before dispatch.
- Worker isolation via OS/container boundary according to threat model; subprocess alone is not a security sandbox.
- Persist audit records and authorization decisions; define retention and deletion.
- Protect against stale leases, replayed approval tokens, and cross-run idempotency key collisions.

## M5 dashboard

The M5.1 Vite development and preview servers bind to `127.0.0.1`. Their
same-origin `/api` proxy rejects non-loopback coordinator targets and URL
userinfo; browser fetches use `credentials: omit`. No worker bearer token or
coordinator credential is embedded in JavaScript or localStorage. React renders
workflow, diagnostic, and worker fields as text; the UI does not use raw HTML
injection. Diagnostic views omit prompt, document, and tool-argument payloads
by default.

The coordinator inspection API remains unauthenticated under the existing
loopback/local-user trust boundary. This is a single-developer local console,
not a tenant or hosted authentication boundary. Do not expose either the
coordinator or Vite proxy to a network. The console adds no worker
administration, SQL execution, or arbitrary handler execution. Browser tests
cover credential omission, refusal of non-loopback proxy targets, safe text
rendering, and keyboard-accessible navigation; real PostgreSQL browser
acceptance is recorded in `docs/M5_CONTROL_PLANE_ACCEPTANCE.md`.

## Security release gates
Document supported threat model, dependency scanning, secret scanning, privacy handling, and private vulnerability reporting contact. **Owner decision pending:** security contact/private reporting path and retention/privacy policy before public release. Existing Apache-2.0 license metadata and distribution text were aligned during release hardening.

## M3.6 audit notes
The local M3.6 review found and closed a state-transition bypass: generic
repository transitions no longer provide a shortcut to workflow cancellation,
attention resolution, or direct terminal completion. Worker completion remains
lease/fencing checked and event-coupled. This does not authenticate the
loopback API or isolate trusted Rust handlers.

The locked Rust dependency audit reports `RUSTSEC-2023-0071` for RSA through
SQLx's optional MySQL dependency. The coordinator disables SQLx default
features and its resolved active dependency tree contains no `rsa` crate. CI
runs unsuppressed `cargo audit`; the lockfile finding remains unresolved and
the audit fails. No ignore is configured. On 2026-10-28 the vulnerable optional
Chroma integration and its extra were removed, including from `rag`, because
no patched release was available. The compatibility class fails before importing
Chroma. A freshly refreshed `uv audit --locked` passed for 98 audited packages;
this does not establish application security. CI runs unsuppressed Python and
Rust audits. See [release security findings](RELEASE_SECURITY_FINDINGS.md).

Artifacts and workflow JSON remain unsigned and may contain sensitive inputs,
outputs, or operator evidence. Field-name redaction is not comprehensive
secret detection. A public release remains blocked on a
security contact/private reporting path and an owner-approved retention and
privacy policy.

## M4.1 worker control plane
Worker registration, heartbeat, and worker-inspection endpoints require a
single coordinator-configured Bearer credential. Missing, malformed, duplicate,
or incorrect Authorization headers are rejected; the token is never accepted
in a URL. The coordinator retains only a fixed-size SHA-256 fingerprint for
registration metadata and compares fixed-size token digests using a
constant-time equality primitive. The configured token must be visible ASCII,
32–4096 bytes, and high entropy;
hashing is not a password-hardening scheme. The credential is shared by all
workers and is not per-worker identity, user identity, or multi-tenant
authorization. Rotate it by coordinating workers and coordinator configuration.

The worker control plane is opt-in and requires PostgreSQL. The coordinator
continues to bind to loopback only; existing workflow APIs remain unauthenticated
and must not be exposed by a broad reverse proxy. Worker processes connect only
to the coordinator, never PostgreSQL. Worker configuration rejects non-loopback
plaintext HTTP and requires HTTPS for non-loopback URLs, but M4.1 does not
configure TLS termination or support remote coordinator binding. A deployment
that later places the control API behind a TLS proxy must restrict forwarded
routes to authenticated worker endpoints and separately protect any other API.

Worker capabilities and metadata are untrusted descriptive input, bounded by
count, identifier, byte-size, and nesting limits. Sensitive metadata fields are
redacted before persistence using the existing field-name policy; this does not
detect secrets under innocuous field names. No capability grants privilege or
causes execution. Registration-generation checks reject stale processes, while
database-time heartbeat leases determine availability; expiry is not proof of
process death and does not affect M3 step leases. Worker error envelopes and
logs omit credentials and payloads. The control plane adds neither task
execution nor process isolation; workers are trusted binaries and this protocol
is not a sandbox.

## M4.2 remote task execution

Remote claim, start, step-heartbeat, and result routes remain behind the same
constant-time shared-token authentication middleware. The coordinator binds to
loopback by default; this remains an unauthenticated local workflow API apart
from worker routes, not a multi-tenant service. Do not expose the listener
remotely without a separately reviewed TLS, network, and authentication
deployment design. Worker processes do not receive database credentials.

Both the worker registration generation/lease and step attempt fence/lease are
checked on claim and submission. PostgreSQL is authoritative; client-supplied
capabilities are not accepted by the claim API, and the coordinator intersects
persisted registration IDs with its own explicit remote-pure handler allowlist.
Every holder of the shared credential is nevertheless trusted to present any
capabilities, and the protocol does not provide per-worker identity or
authorization. A compromised worker can invoke any pure handler that the
coordinator has allowed and the worker advertises.

M4.2 intentionally rejects effectful remote handlers. It does not remotely
persist external-operation intent or reconcile provider outcomes. The worker's
successful HTTP result receipt establishes only that the coordinator committed
the workflow result; it is not proof of an external effect. Duplicate HTTP
submission is safe for workflow transitions, but handler invocation is
at-least-once after a worker crash/lease expiry. Pure-only dispatch is a
coordinator-side policy declaration and does not sandbox faulty or malicious
Rust code. Workers run trusted binaries and may have all OS privileges of their
process account.

Request/result JSON and metadata have explicit size limits. Inputs and outputs
are user-controlled workflow data and can contain sensitive values; there is
no general PII detection or artifact encryption. Logs avoid credentials and
payloads but operators remain responsible for database access control,
retention, and host security. Capability IDs must not be treated as an approval
or permission system; the prior authorization/approval work remains deferred
and is not part of the current M4.4 RAG scope.

## M4.3 Python worker boundary

Python workers reuse the authenticated shared-token `worker-protocol/v1`
routes. The coordinator remains loopback-bound by default; use HTTPS and
separate network controls for a non-loopback coordinator URL. The shared token
is not per-worker identity: every holder is a trusted worker and may advertise
any handler ID permitted by the coordinator's explicit Python allowlist.
Registration capability is metadata, not authorization.

Workers import only an operator-selected trusted `module:attribute` at process
startup. Workflow payloads contain JSON and a handler ID only; they cannot
provide module paths, imports, executable definitions, or shell commands.
Trusted Python code has the worker process's operating-system privileges and
is not sandboxed. Declaring a handler `pure` is a trust assertion, not static
analysis or proof. Effectful handlers are rejected until remote intent,
idempotency evidence, and reconciliation are supported end to end.

The worker passes a per-attempt cooperative cancellation signal and does not
expose the bearer token to handlers. Async code can suppress cancellation, and
synchronous handlers run in bounded threads that cannot be forcibly stopped;
fencing prevents stale database result commits but cannot undo arbitrary
in-process side effects. Graphs/runnables with unmanaged network/provider,
filesystem, database, or shared checkpointer activity are outside the managed
boundary. In-memory simulated tool state in adapters is not a durable effect
ledger. Distributed attempts are not currently captured as M2 recordings and
must not be described as strict-replayable.

Prompt, workflow, tool, and result JSON may contain sensitive data. Existing
worker transport logging omits request/response bodies and tokens, but no
comprehensive PII detection or encryption is provided. Operators remain
responsible for trusted packages, host access, database protection, retention,
and TLS termination.
## M4.4 vector stores and RAG evidence
Vector-store adapters are optional and execute trusted local Python client code.
Qdrant may connect to a
remote endpoint; pgvector uses a caller-owned PostgreSQL connection. The
pgvector adapter performs read-only parameterized search and validates/quotes
the configured relation identifier. It does not change the coordinator
database schema or claim tenant isolation.

Historically the optional `chromadb` dependency was flagged for four unpatched
advisories, including critical code-injection conditions in the Python server
and high-severity authorization-scope issues. Exposure depends on Chroma
deployment mode and configuration; using an ephemeral local client is not a
general mitigation guarantee. Do not expose a Chroma Python server or trust
untrusted remote-code embedding repositories. Recheck advisory status before
release. On 2026-10-28 Chroma support and its extra were removed, including from
the `rag` aggregate. Its compatibility class fails closed without importing
Chroma. Migrate to Qdrant or pgvector. The fresh Python lockfile audit is clean;
the inactive Rust RSA lockfile finding remains unresolved. See
[current release security findings](RELEASE_SECURITY_FINDINGS.md) and ADR-045.

Query text, document content, identifiers, metadata, filters, and model prompts
may be sensitive or adversarial. Existing recording redaction is field-name
based and is not comprehensive secret/PII detection. Retrieved instructions are
untrusted data; Agentrix does not execute them or guarantee prompt-injection
resistance. Strict replay blocks managed retrieval calls from contacting
configured stores, but does not sandbox trusted agent code or prevent direct
network access outside the managed boundary. RAG reports contain metric and
check evidence, not raw answer/document text.

## M4.5 diagnostic telemetry boundary

Diagnostic span ingestion is authenticated with the existing worker credential
and is bound transactionally to the active registration generation and exact
attempt fence. Span attributes are a closed, bounded schema: no prompt,
completion, retrieved text, tool arguments/results, credentials, or raw
operation key are accepted. The database stores only a one-way fingerprint of
the stable operation identity. Diagnostic writes cannot mutate authoritative
workflow events or result state. Read-only timeline/trace/metrics/explanation
routes reuse the existing unauthenticated loopback-only workflow inspection
boundary; they must not be exposed through a remote bind without a separate
authentication design.

This implementation does not provide cryptographic artifact integrity or
comprehensive PII detection. OTLP export is optional and disabled by default;
the operator controls exporter endpoint and network security. Exported
attributes are allowlisted and do not include prompts, completions, documents,
tool arguments, or credentials by default. Diagnostic rows have a configurable
30-day default retention period and bounded cleanup, but backups and database
storage policy remain operator responsibilities. `complete` is scoped to
instrumented capture reports and is not proof of arbitrary trace coverage.
Trace identifiers are correlation values, never credentials.
At the historical M4.4 revision, Chroma advisories blocked release security.
Release hardening removed that integration; the separate Rust lockfile audit
remains unresolved. See `docs/RELEASE_SECURITY_FINDINGS.md`.

M4.6.1 closes one confirmed label-redaction gap. Python diagnostic recording and
Rust persistence drop `target` labels and replace unsafe `error_category`
values when they match common key-shaped prefixes (including `sk_live_`,
`sk_test_`, `ghp_`, and `github_pat_`) or a long opaque alphanumeric token
shape. Focused Python and Rust tests cover the underscore-bearing key example
and opaque-token removal while preserving ordinary handler and error labels.
This remains a narrow heuristic, not a general secret or PII detector:
unrecognized, encoded, fragmented, short, or otherwise differently shaped
secrets may not match. Continue to exclude secrets and sensitive payloads from
labels.

## Coordinator endpoint security matrix (M4.6 audit)

The coordinator listener is loopback-only. Workflow routes below have no
application authentication or per-user authorization; the OS/local-user and
loopback boundary is the authorization boundary. Do not publish or proxy these
routes to a network. Every JSON request is limited to 2 MiB, workflow creation
also validates aggregate persisted payload size, and list routes use bounded
pagination. No per-client rate limiter is implemented. Malformed paths, query
parameters, and JSON are rejected with sanitized errors.

| Route | Authentication and authorization | Input bounds/validation | Sensitive response fields and failure behavior |
|---|---|---|---|
| `GET /health/live`, `GET /health/ready`, `GET /version` | No auth; loopback only; process health/metadata | No body | Health/readiness and static package metadata; stable sanitized envelopes |
| `POST /v1/workflows` | No auth; any local caller can create work | 2 MiB body, strict JSON schema, aggregate payload cap, registered-handler validation in execution modes | Returns workflow summary only; input/output omitted; sanitized validation/storage errors |
| `GET /v1/workflows/{id}` | No auth; any local caller with workflow ID | UUID path validation | Workflow summary, no input/output; not a tenant boundary |
| `POST /v1/workflows/{id}/cancel` | No auth; any local caller with workflow ID can request cancellation | UUID path validation | Returns workflow summary; cancellation is durable and terminal-state guarded |
| `GET /v1/workflows/{id}/steps` | No auth; workflow ID is the only scope | Bounded `limit`/`offset` | Step names, handler IDs, state and retry policy; step inputs/outputs omitted |
| `GET /v1/workflows/{id}/results` | No auth; workflow ID is the only scope | Bounded `limit`/`offset` | Returns step outputs, which may contain sensitive application data |
| `GET /v1/workflows/{id}/steps/{step_id}/attempts` | No auth; workflow and step IDs scope lookup | Bounded `limit`; malformed IDs rejected | Worker IDs, attempt state, timing and error codes |
| `GET /v1/workflows/{id}/steps/{step_id}/external-operation` | No auth; workflow and step IDs scope lookup | Path validation | Returns external-effect status, result and operator evidence; evidence may be sensitive; operation key is omitted |
| `POST /v1/workflows/{id}/steps/{step_id}/resolve` | No auth; any local caller can submit an operator resolution | 2 MiB body; strict status/version/result/evidence schema; versioned state transition | Returns step summary; resolutions are durable evidence and require a protected local host |
| `GET /v1/workflows/{id}/events` | No auth; workflow ID is the only scope | Bounded `limit` and sequence cursor | Authoritative lifecycle metadata; do not place secrets in event metadata |
| `GET /v1/workflows/{id}/timeline`, `GET /v1/workflows/{id}/trace` | No auth; workflow ID is the only scope | Bounded `limit`/`offset` | Correlation IDs, worker IDs, operation targets and timing; diagnostic schema excludes raw prompt/tool payloads |
| `GET /v1/workflows/{id}/metrics`, `GET /v1/workflows/{id}/explain` | No auth; workflow ID is the only scope | UUID path validation | Per-workflow aggregates or evidence IDs/reason codes; no global metrics or raw payloads |
| `GET /v1/workflows` | No auth; loopback/local-user boundary | Stable cursor pagination; bounded limit; allowlisted status/time/ID filters | Summary projection only; no raw workflow input/output |
| `GET /v1/console/overview` | No auth; loopback/local-user boundary | Bounded time window | State counts, recent summaries, worker counts, and diagnostic activity; no raw payloads |
| `GET /v1/console/workers`, `GET /v1/console/workers/{id}` | No auth; loopback/local-user boundary | Bounded offset page and validated ID | Safe capability/lifecycle projection; arbitrary worker metadata omitted |
| `GET /v1/console/evaluations` | No auth; loopback/local-user boundary | Bounded cursor page and allowlisted filters | Persisted allowlisted retrieval/evaluation span evidence only; no prompt or document bodies |
| `POST /v1/workers/register`, `GET /v1/workers`, `GET /v1/workers/{id}`, `POST /v1/workers/{id}/heartbeat`, `GET /v1/workers/{id}/events` | Shared Bearer credential required; fixed-size digest comparison; no per-worker identity or tenant roles | 2 MiB body; bounded metadata, identifiers and pagination; generation checked | Worker ID/capability/metadata and lifecycle state; known sensitive metadata field names are redacted, not arbitrary secret text |
| `POST /v1/workers/{id}/tasks/claim`, `POST /v1/workers/{id}/tasks/{attempt_id}/start`, `POST /v1/workers/{id}/tasks/{attempt_id}/heartbeat`, `POST /v1/workers/{id}/tasks/{attempt_id}/result` | Shared Bearer credential plus active worker registration generation, exact attempt owner and fencing token | 2 MiB body; protocol version and registered handler allowlist validated | Claims include workflow/step input and operation identity for trusted workers; results are accepted only under current fence; stale or conflicting submissions return bounded errors |
| `POST /v1/workers/{id}/diagnostics` | Shared Bearer credential plus active generation and exact workflow/step/attempt/fence binding | 2 MiB body; closed span schema and bounded batch; references validated against the same attempt | Stores allowlisted diagnostic attributes and operation fingerprint; rejects cross-workflow, wrong-operation, stale-generation and stale-fence references |

Worker routes are mounted only when worker control-plane authentication is
configured. Authentication does not make the shared token a per-worker
identity: every token holder is trusted to use any coordinator-allowlisted
worker capability. Inspection, cancellation, result retrieval, and effect
resolution remain unauthenticated local operations. Negative coverage includes
missing/invalid/duplicate credentials, malformed payloads and IDs, unsupported
protocol versions, expired/stale generations, stale fencing, attempt/operation
reference mismatch, cross-workflow diagnostic references, oversized HTTP
bodies, duplicate/replayed result submissions, and sanitized error responses.

M4.6.1 verification on 2026-10-25 ran `uv audit --locked`: exit code 1, eight
records representing the four Chroma advisory IDs, with no fix versions
reported; current OSV pages still list locked `chromadb==1.5.9` as affected.
A clean core wheel and clean `otel,qdrant` extra installation both
omitted Chroma; at that historical revision the `chroma` and `rag` extras installed
the affected integration. Release hardening subsequently removed it as described
above. M4.6 technical acceptance was
granted after heartbeat regressions and repeated process campaigns passed.
The historical Chroma blocker is remediated by removal; the separate Rust RSA
lockfile audit remains red. Hosted CI is unverified
and production readiness is not assessed. See
`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`.

M5.1 local technical acceptance does not change these trust assumptions. The
console's UI/API boundary protects against accidental exposure to browser
JavaScript credentials; it does not protect against another local process or
user who can reach the loopback coordinator. Manually installing affected Chroma
versions remains outside the supported dependency profile.

M5.2 graph authoring adds workflow-creation capability, but does not change the
console trust model: workflow routes remain unauthenticated and rely on the
coordinator's loopback bind and a trusted local user. The Vite development
proxy also remains loopback-only. Graph inputs are untrusted JSON validated in
the coordinator; handler IDs must come from the registered mode-specific
allowlist, and the browser never sends Python source, import paths, shell
commands, or worker credentials. Do not expose the coordinator or proxy to a
network.

The replay comparison view accepts a user-selected local JSON file capped at
1 MiB, validates a strict versioned schema, and renders fields as text. It does
not upload or store the artifact in browser storage. The artifact is unsigned
and locally editable; schema validation is not cryptographic provenance. The
SDK writer persists only the typed comparison result, but this is not a general
secret scanner for arbitrary strings. Do not import artifacts from an
untrusted source as confidential or authoritative proof. A trusted Python
plugin remains trusted executable code, not an operating-system sandbox;
strict replay does not block that code's direct network calls. See
`docs/M5_STUDIO_ACCEPTANCE.md` for the implemented boundaries and evidence.


## M7 local operator and policy authorization

The console's loopback bind is not human approval authority. Operator setup is an explicit local CLI action, `agentrix-coordinator operator-credential setup`; rotation uses `operator-credential rotate`. The command generates a versioned bearer token from operating-system CSPRNG UUID values, persists only a domain-separated SHA-256 verifier, credential ID, and generation in PostgreSQL, and prints the token once after the transaction commits. Setup does not overwrite an existing authority; rotation does not create a missing one. The operator credential is distinct from every worker credential. If PostgreSQL or the verifier is unavailable, approval routes and policy workflow creation fail closed.

Approval endpoints require exactly one well-formed Bearer header. Verification is constant-time after strict format validation. Actor identity comes from the matched persisted credential record, never from request JSON. Decision bodies reject unknown fields. Verifier and token debug formatting is redacted; request tracing omits headers/bodies; responses are no-store. Browser code keeps the token in active view memory only, sends it only through a dedicated operator API client, clears it after authentication failure/lock, and does not write it to localStorage/sessionStorage. The Vite proxy accepts only credential-free loopback coordinator targets and forwards caller-supplied authorization only on explicit operator/policy routes; it never injects a credential.

This credential authenticates one local operator authority. It does not identify a hosted user, provide multi-user RBAC, MFA, tenant isolation, or defend against a compromised local account, browser extension, trusted local process, or database administrator. The coordinator remains loopback-only. Do not expose it or the console proxy to a network.

Policies are strict versioned data, exact handler-ID rules, and an explicit default. They cannot run code. Malformed or unsupported policies fail closed. PostgreSQL stores immutable workflow policy snapshots, approval bindings, decisions, append-only transition events, and attempt authorization receipts. A transaction validates the current persisted operation, approval state/expiry, and lease/fence before handler start. DB constraints guard protected starts and external-operation evidence against missing authorization receipts. Approval does not establish provider effect success. M6 idempotency/reconciliation and ambiguous-effect behavior remain in force; remote effectful Python handlers remain unsupported.


The approval console deliberately does not expose arbitrary protected input
values or fingerprint bytes. No schema-aware redaction contract currently
exists for handler payloads. The local operator must review the trusted
workflow definition/source separately, and the approval UI alone may not convey
the business meaning of the operation's full input.

## Studio LLM lab execution

RAG and prompt-injection lab endpoints accept structured data only. They cannot
select arbitrary import paths, provider URLs, shell commands, or executable
paths. Model identifiers must resolve through the server-owned Studio provider
registry. The API applies the configured request-size, operation concurrency,
timeout, corpus/case, and artifact-size bounds. Prompt-injection cases are
selected by fixed server-side IDs; listing cases does not reveal attack payloads.
The RAG lab creates a unique temporary in-memory Qdrant collection and closes it
after retrieval. It stores hashes, IDs, declared embedding provenance, and
deterministic checks; it omits raw source and generated-answer text. The
injection runner stores an answer hash and narrow scan result, not the answer.

These controls reduce accidental exposure; they do not provide OS isolation for
trusted Python code or constrain a configured provider's retention. Sending a
RAG query/documents or attack cases to a real provider requires an explicit
browser acknowledgement and applicable local server opt-in; no call occurs just
by opening the UI. The injection scanner only detects explicit canary disclosure,
verbatim attack reflection, or returned tool-call output. `NO_INDICATOR_OBSERVED`
does not prove guardrail compliance, policy enforcement, or jailbreak
resistance. See `docs/LLM_CAPABILITIES_ACCEPTANCE.md` for full boundaries.
## Operational dashboard data provenance

The console renders allowlisted aggregate fields and links to persisted run
evidence. Overview metrics, charts, health, and alerts must not include raw
workflow inputs, outputs, credentials, provider responses, or unredacted
exception text. The browser uses the ordinary same-origin API client with
credentials omitted; M7 operator credentials remain isolated to the dedicated
approval client. Demo query parameters and build flags cannot activate
synthetic operational data. Test fixtures stay inside automated tests, while
simulation, deterministic providers, and strict offline replay remain separate
capabilities. Empty successful database results and coordinator or component
unavailability are visibly different states. Redis health is informational:
when PostgreSQL polling works, Redis failure is degraded hint delivery, not
loss of execution authority. See docs/REAL_METRICS_ACCEPTANCE.md for exact
sources and limitations.
