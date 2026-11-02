# API and CLI contracts (targets)

## Python SDK — M1
```python
import asyncio

from agentrix import Agentrix, ExecutionContext, JsonObject, load_scenario


async def support_agent(
    input_data: JsonObject, context: ExecutionContext
) -> JsonObject:
    order = await context.tools.call("lookup_order", order_id="123")
    refund = await context.tools.call(
        "refund_order", order_id="123", idempotency_key="refund:123"
    )
    return {
        "reply": f"Received: {input_data['message']}",
        "order": order["order"],
        "refund": refund,
    }


app = Agentrix()
app.register_agent("support-agent", support_agent)
app.register_reference_tools(idempotent_refunds=True)
scenario = load_scenario("scenarios/examples/refund-timeout.yaml")
result = asyncio.run(app.run(scenario, record=True))
print(result.run_id, result.status, result.output, result.effects)
print(result.recording_id, result.recording_completeness, result.recording_path)
```
The runner accepts sync and async callables with `(input_data, context)` arguments. `AgentOutput` is a JSON object. M1.3's optional `tool_handles` argument remains available; M1.4 adds `context.tools.call(...)` for async agents and `context.tools.call_sync(...)` for sync agents. Tools are registered in Python with strict Pydantic argument models. `app.register_reference_tools()` adds deterministic order lookup and refund handlers; `idempotent_refunds=True` enables per-run key deduplication. `ExecutionResult` exposes final `status`, `invocation_outcome`, typed `assertions`, `simulation_state`, committed `effects`, ordered `events`, and `report_path` when persistence succeeds. Pass `report_dir=...` to `Agentrix` to select a local report root in tests or applications; the default is `.agentrix/runs/`.

`status` is the final scenario outcome (`PASSED`, `FAILED`, `ERROR`, or `TIMED_OUT`); `invocation_outcome` separately records whether agent execution succeeded, failed, timed out, or never started. A valid completed invocation passes only when every configured assertion passes. Assertions are collected from partial state/effect evidence on errors or timeouts, but cannot promote those runs to `PASSED`. The version-1 report is written atomically to `.agentrix/runs/<run-id>/report.json`; reports are size-bounded and redact sensitive values. If persistence fails after an otherwise `PASSED` or `FAILED` run, the result becomes `ERROR` with `report_error` and no report path. Agents can catch `ToolTimeoutError`, `SimulatedServiceError`, and `ToolCallLimitError` from the explicit simulation boundary. Arbitrary Python or network calls are not intercepted. A reused idempotency key with different validated arguments fails; keys are scoped to a tool and one run.

## Optional LangGraph adapter (M2.4)
Install the adapter without adding framework dependencies to Agentrix core:

```sh
pip install 'agentrix[langgraph]'
```

From a source checkout, `uv sync --locked --all-packages --all-extras`
installs the optional dependency for examples and tests. Wrap a compiled graph
in the existing async agent protocol; input/output mappings are explicit and
graph state is recreated from a deep-copied initial state on each run:

```python
from agentrix import ExecutionContext
from agentrix.integrations.langgraph import LangGraphAgent, make_agentrix_tools
from langgraph.graph import StateGraph

app.register_reference_tools(idempotent_refunds=True)
tools = make_agentrix_tools(app.tools)
builder = StateGraph(State, context_schema=ExecutionContext)
graph = builder.compile()  # builder may use ToolNode(tools)
app.register_agent(
    "support-graph",
    LangGraphAgent(
        "support-graph",
        graph,
        initial_state={"messages": []},
        input_mapper=lambda data: {"messages": data["messages"]},
        output_mapper=lambda state: {"answer": state["messages"][-1].content},
    ),
)
result = await app.run(scenario, record=True)
```

Nodes may instead call `runtime.context.tools.call(...)` directly. `ToolNode`
wrappers use LangGraph's injected per-invocation `ToolRuntime` context, never a
global or captured run context. Managed calls therefore retain normal tool
validation, limits, simulation, fault, effect, capture, replay, and regression
semantics. Only calls crossing this boundary are covered. Compile graphs without
a checkpointer: non-null checkpointers are rejected because their persisted
state isolation is controlled externally. A graph may define arbitrary state;
input and output mappers handle non-object graph state/output shapes explicitly.
Compile graphs with `context_schema=ExecutionContext` when nodes or injected
tools use `runtime.context`; graph-specific state types remain user-defined.

M2.1 adds `record: bool = False` to `Agentrix.run()` and `recording_dir=` to
`Agentrix`. Recording is disabled by default. When requested, `ExecutionResult`
adds `recording_id`, `recording_path`, `recording_completeness`, and a separate
`recording_error`; a recording-write failure does not rewrite scenario status, but
is explicit in the result. The CLI returns exit code `2` for a requested recording
that is incomplete or failed. `read_recording(recording_id, recording_dir)` loads
and validates a redacted schema-v1 recording without executing code. Recording
paths default to `.agentrix/recordings/<recording-id>/recording.json`.

```sh
agentrix test scenarios/examples/refund-safe.yaml --record
```

This records only calls through registered Agentrix simulated tools. It does not
capture direct network/provider calls.

M2.2 adds strict SDK replay. Register the recorded agent under its recorded name
and call `await app.replay(recording_id)`. The runtime reads a validated recording
from `recording_dir`, preflights completeness/canonicalization/payload
availability, and supplies a replay-only `context.tools` boundary. No simulation
session or registered tool handler is used. `ReplayResult` reports `REPLAYED`,
`DIVERGED`, or `AGENT_ERROR`, consumed/expected interaction counts, source IDs,
mismatch/error evidence, and historical effect IDs. `REPLAYED` is not scenario
assertion success. `newly_committed_effect_ids` is always empty; state and
assertions are not reconstructed or reevaluated.

```python
import asyncio
from agentrix import Agentrix
from my_agents import unsafe_refund_agent

app = Agentrix(recording_dir=".agentrix/recordings")
app.register_agent("unsafe-refund", unsafe_refund_agent)
result = asyncio.run(app.replay("<recording-uuid>"))
print(result.outcome, result.consumed_interaction_count)
```

New recordings include canonicalized agent input for this CLI/API path. Older
schema-v1 recordings without input remain readable but fail replay preflight.
Redacted or unavailable input, request arguments, idempotency keys, or successful
responses also fail with `ReplayUnavailableError`; no placeholder or live
fallback is used. M2.1 redacts idempotency keys, so the safe refund recording is
not replayable under the current privacy policy.

M2.3 adds evidence-aware regression over strict replay. Register the recorded
agent, then call `await app.regress(recording_id)`. By default, managed
interactions and agent-output equivalence are required; managed interactions
cannot be disabled. `required_categories` selects the optional required
categories from `EvidenceCategory` (an explicit set replaces the default
agent-output requirement). Assertions and final state remain
unavailable because replay does not recreate effects/state or reevaluate
assertions. The typed `RegressionResult` contains category statuses,
value-free differences, unavailable evidence, and provenance IDs; it does not
include agent output values.

```python
import asyncio

from agentrix import Agentrix, EvidenceCategory
from my_agents import unsafe_refund_agent

app = Agentrix(recording_dir=".agentrix/recordings", report_dir=".agentrix/runs")
app.register_agent("unsafe-refund", unsafe_refund_agent)
result = asyncio.run(app.regress("<recording-uuid>"))
print(result.status, result.evidence)

# Historical PASS is not reused as a replay-time assertion result.
result = asyncio.run(
    app.regress(
        "<recording-uuid>",
        required_categories={EvidenceCategory.ASSERTIONS},
    )
)
```

M1.5 creates a fresh fault schedule and invocation budget per run. Fault occurrences count handler attempts; tool-call limits count invocations through the registered boundary. M1.6 evaluates actual committed effect records and strict final-state values, then persists the typed result in a redacted version-1 JSON report. No scenario execution or report retrieval CLI is added until M1.7.

## CLI milestones
| Command | Milestone | Exit behavior |
|---|---|---|
| `agentrix --help` | M1.1 | 0 |
| `agentrix validate <file>` | M1.2 | 0 valid, nonzero invalid |
| `agentrix test <scenario.yaml>` | M1.7 | 0 `PASSED`, 1 assertion `FAILED`, 2 invalid input/execution/timeout/report error |
| `agentrix test <scenario.yaml> --record` | M2.1 | Same scenario codes; 2 if requested recording is incomplete or fails |
| `agentrix report <run-id>` | M1.7 | 0 report displayed, 2 unsafe/missing/malformed/unsupported report |
| `agentrix replay <recording-id>` | M2.2 | 0 exact replay, 1 divergence, 2 unavailable/invalid/agent error |
| `agentrix regress <recording-id>` | M2.3 | 0 required evidence matches, 1 regression/divergence, 2 unavailable/invalid/error |
| `agentrix ui` | M5 | loopback only by default |

Multi-run baseline comparison is deferred; no `agentrix compare` command is
implemented in M2.6.

`agentrix report <run-id> --json` prints the validated, redacted schema-v1 JSON report. Both report commands accept `--runs-dir` to select an artifact directory; the default is `.agentrix/runs`.

`agentrix replay <recording-id> --recordings-dir <directory>` uses the same
`agentrix.agents` entry-point group, selected by the recording's agent identifier.
`--json` emits the typed replay result. Exit `0` means the managed interaction
sequence was consumed exactly and the agent returned valid JSON; it is not proof
that scenario assertions passed. Exit `1` reports a sequence/tool/argument
divergence. Exit `2` reports invalid, incomplete, unsupported or unavailable
capture data, a missing plugin, or agent execution error. Replay never consults
registered tool handlers. Installed plugins are trusted Python, not sandboxed;
direct external calls outside `context.tools` are not intercepted.

`agentrix regress <recording-id>` resolves the recording's trusted installed
agent, runs strict replay, and compares the managed interactions and agent
output against the linked source run report. `--runs-dir` selects source report
storage; `--recordings-dir` selects recording storage; `--json` emits the typed,
value-free comparison result. Repeat `--require` with `agent_output`,
`assertions`, or `final_state` to require those categories; managed interactions
are always required. Explicit values replace the default optional agent-output
requirement; without `--require`, both interactions and output are required.
Assertions/state currently report unavailable. Exit codes
are 0 for `MATCH`, 1 for `REGRESSION` or `DIVERGED`, and 2 for unavailable
required evidence, invalid artifacts/plugins, or replay errors. Optional
unavailable categories are reported and do not prevent `MATCH`; differences in
any compared category produce `REGRESSION`.

The CLI resolves `scenario.agent` only through the installed `agentrix.agents` entry-point group. An entry point loads a synchronous registration callable accepting an `Agentrix` instance; it must use `app.register_agent(name, callable)` and explicitly register required simulated tools through the SDK. Only the selected entry point is loaded. This is an extension mechanism, not a Python sandbox: installed agent packages execute with the user's privileges and must be trusted. SDK users can continue to register agents directly without package metadata.

`agentrix validate` does not resolve or import an agent. The `test` command validates YAML first, then resolves the exact entry point matching `scenario.agent`, runs locally, persists the report, and displays redacted report evidence. No arbitrary expressions, imports, or code are read from YAML.

## M3.1–M3.4 Rust coordinator HTTP API
All modes expose:

| Method | Route | Response |
|---|---|---|
| `GET` | `/health/live` | `200 {"status":"live"}` |
| `GET` | `/health/ready` | `200 {"status":"ready"}` |
| `GET` | `/version` | `200 {"service":"agentrix-coordinator","version":"0.1.0"}` |

In stateless mode, readiness reports process-level HTTP capability. In
PostgreSQL metadata mode it returns `503 {"status":"not_ready"}` when required
database access fails; liveness is independent. Execution mode additionally
requires a live in-process worker pool for readiness. Neither mode reports
Python worker availability.

Persistent mode adds the following routes:

| Method | Route | Behavior |
|---|---|---|
| `POST` | `/v1/workflows` | Atomically create a pending run, initial pending steps, and creation events; return `201` metadata |
| `GET` | `/v1/workflows/{id}` | Read workflow metadata |
| `GET` | `/v1/workflows/{id}/steps?limit=50&offset=0` | List steps in declared ordinal order; page size 1–100 |
| `GET` | `/v1/workflows/{id}/events?limit=50&after_sequence=0` | List events by ascending event sequence |
| `GET` | `/v1/workflows/{id}/steps/{step_id}/attempts?limit=50` | List persisted attempts in attempt-number order; page size 1–100 |
| `GET` | `/v1/workflows/{id}/steps/{step_id}/external-operation` | Read the step's operation status, version, sanitized evidence, and timestamps; operation key is omitted |
| `POST` | `/v1/workflows/{id}/cancel` | Atomically cancel a nonterminal workflow and invalidate any active lease |
| `POST` | `/v1/workflows/{id}/steps/{step_id}/resolve` | Resolve an unknown external operation using expected version and structured evidence |

Creation accepts strict JSON with `name`, `input`, and optional `steps`
(`name`, optional `id`, optional `handler_id`, optional `input`, optional
`retry_policy`). Omitted step IDs are generated by the coordinator. A retry
policy contains `max_attempts`, `initial_delay_ms`, `max_delay_ms`,
`backoff_multiplier_milli`, `jitter_percent`, `retryable_error_categories`,
and `handler_safety`. Bounds are 1–10 attempts, 50–300000 ms delays, 1–10x
backoff, and 0–50% jitter. Defaults are three claims, 1000/60000 ms delay
bounds, 2x backoff, zero jitter, no retryable categories, and
`NON_REPEATABLE` safety. In execution mode, at least one step and a registered
`handler_id` on every step are required; an unknown handler is rejected before
persistence. The persisted safety declaration must match the registered
handler's safety. `register()` defaults to `NON_REPEATABLE`; use
`register_with_safety()` for an explicit repeatability contract. Metadata-only
mode remains able to create empty or handler-less workflows. Unknown fields
and malformed JSON receive a fixed error envelope. HTTP responses omit
workflow/step inputs and outputs. A workflow aggregate payload is limited to 1
MiB and 256 steps; request bodies are capped at 2 MiB. Identifiers must be
lowercase hyphenated UUIDs.

Execution is enabled only with
`AGENTRIX_PERSISTENCE_MODE=postgres` and
`AGENTRIX_EXECUTION_MODE=enabled`. Workers poll PostgreSQL (no in-memory queue
is authoritative), execute only explicitly registered Rust handlers, and use
sequential declared order. A step receives its own JSON input; earlier step
outputs are not implicitly passed forward. The built-in coordinator binary
registers only `json.identity`; library embedders may construct and register
their own trusted handlers. Handler code is never loaded from the database.

The worker creates attempts with database-time leases and monotonically
increasing per-step fencing tokens. Heartbeats, result commits, failures, and
workflow cancellation validate the active owner/attempt/token in PostgreSQL.
Every claim consumes the persisted attempt budget, including lease recovery.
Retry schedules use PostgreSQL time and remain in `RETRY_WAIT` until due; safe
failure categories and an explicit handler retry-safety contract are both
required. A stable operation UUID is persisted per workflow step and reused
across attempts; attempt IDs and fencing tokens remain distinct.

Effectful handlers can declare an external operation in `ExecutionContext`
before provider action and record a confirmed/unknown result with structured
evidence. Reconciliable handlers may query provider state after an ambiguous
timeout or lease loss; reconciliation never repeats the action. Unsafe or
unknown outcomes pause the workflow in `NEEDS_ATTENTION`. A successful
`CONFIRMED_APPLIED` record completes from evidence without repeating the
provider request. These are cooperative protocols: provider idempotency and
reconciliation correctness are not guaranteed by Agentrix. Execution remains
at-least-once where retries are explicitly safe, not exactly-once.

Manual resolution accepts `expected_version`, `status` (`CONFIRMED_APPLIED` or
`CONFIRMED_NOT_APPLIED`), optional `result` for applied outcomes, and object
`evidence`. Stale versions return `409`; resolving as not applied resumes only
when attempt budget remains. The route is unauthenticated and available only
on the loopback local-development service.

Attempt records expose identifiers, status, fencing token, database timestamps,
and safe error codes only. Workflow status and event history are queryable using
the existing GET routes. All routes remain unauthenticated and loopback-only.

Transition and event consistency is provided by the repository, not the HTTP
API. PostgreSQL uses parameterized runtime-checked SQLx queries; isolated
PostgreSQL integration tests validate migrations and behavior. The service
binds to loopback only; local processes can access its unauthenticated
workflow API, and remote binding remains disabled until authentication is
implemented. Unknown routes return `404`, unsupported methods `405`,
stale versions `409`, malformed requests `400`, oversized payloads `413`,
and unavailable required persistence `503`, using a fixed JSON error envelope.

## Python durable coordinator client (M3.5)
M3.5 adds an optional `agentrix[durable]` client for the existing Rust
coordinator's versioned `/v1` workflow API. The client submits only handler
identifiers and JSON data; it never serializes Python callables, local
scenarios, or local-run artifacts. At M3.5 the coordinator executed only
registered Rust handlers. M4.3 adds a separate authenticated worker protocol
for locally registered Python handlers explicitly allowlisted by the
coordinator as pure; this does not change workflow submission or make arbitrary
Python agents durable. The current binary registers `json.identity`; other
handler identifiers are accepted only when registered and allowlisted by the
coordinator.

The client uses async HTTP/JSON, strict Pydantic response models, lowercase
hyphenated UUIDs, UTC ISO-8601 timestamps, and the Rust API's uppercase
`SCREAMING_SNAKE_CASE` statuses. Additive unknown response fields are ignored
for forward compatibility; unknown status and retry enum values fail response
validation. JSON property names remain the existing Rust `snake_case` names.
List methods make one bounded page request at a time: steps use `limit` (1–100)
and `offset`, events use `limit` (1–100) and exclusive `after_sequence`, and
attempts use `limit` (1–100). No client method automatically polls except the
explicit bounded wait helper.

| Method | Route | Contract |
|---|---|---|
| `POST` | `/v1/workflows` | Existing create request; `201` returns metadata; no automatic retry |
| `GET` | `/v1/workflows/{id}` | Existing workflow metadata and durable status |
| `GET` | `/v1/workflows/{id}/steps` | Existing ordered step metadata and retry policy |
| `GET` | `/v1/workflows/{id}/results` | M3.5 read-only addition; ordered persisted step outputs, no inputs |
| `GET` | `/v1/workflows/{id}/events` | Existing append-only events in sequence order |
| `GET` | `/v1/workflows/{id}/steps/{step_id}/attempts` | Existing bounded attempt history |
| `GET` | `/v1/workflows/{id}/steps/{step_id}/external-operation` | Existing redacted external-effect state and evidence |
| `POST` | `/v1/workflows/{id}/cancel` | Existing cancellation; no client-side version retry |
| `POST` | `/v1/workflows/{id}/steps/{step_id}/resolve` | Existing resolution; caller supplies `expected_version` and evidence |

Workflow and step inputs/outputs remain omitted from existing metadata routes.
The results route is explicit opt-in access to persisted step outputs and does
not expose workflow input. Each result item includes `has_output` separately so
an absent output differs from a persisted JSON `null`. Result payloads remain
subject to the coordinator's existing request/database payload limits and the
loopback-only, unauthenticated trust boundary.

All routes use the existing fixed error envelope
`{"error":{"code":"...","message":"..."}}`: malformed input is `400`,
unknown resources `404`, stale resolution versions `409`, oversized requests
`413`, and unavailable persistence `503`. The Python client exposes structured
errors using status and a constrained error code, not arbitrary response-body
text. Unknown handler IDs in execution mode receive the existing sanitized
`400 invalid_workflow` response before workflow persistence.

Workflow creation is not idempotent. The client does not retry mutations. A
timeout or connection loss while creating raises
`AmbiguousWorkflowSubmissionError`; it does not prove the coordinator failed to
commit. Callers should retain their business-level correlation data and inspect
the coordinator before manually submitting again. This is distinct from the
stable Rust step operation key used by M3.4 for external-effect safety; M3.5
does not add an HTTP idempotency key or server-side deduplication.

`AsyncDurableClient.wait_for_workflow()` is opt-in, uses a monotonic overall
deadline and configurable polling interval, and returns when the workflow is
terminal or `NEEDS_ATTENTION`. A client wait timeout raises a separate typed
exception carrying the last observed workflow, or `None` if the first read
does not finish before the deadline; it does not change or infer the workflow's
status. The overall deadline also bounds each in-flight read. Async cancellation
propagates. No background poller is started automatically.

CLI access is deliberately separate from local `agentrix test`: `agentrix
durable submit` accepts a JSON workflow request, while status/steps/results/
events/attempts/effect/cancel/resolve commands call only their corresponding
coordinator routes. The CLI never starts PostgreSQL or the Rust service. The
client defaults to loopback; explicitly configured remote HTTP(S) URLs are the
caller's responsibility and do not weaken the coordinator's loopback bind
restriction.

This client does not package or submit Python agent code for execution. A
trusted Python worker application separately registers local code and receives
allowlisted assignments through the existing versioned worker protocol. The
coordinator remains responsible for claim/lease, heartbeat, attempt identity,
fencing, retry, and result persistence. Tonic/Prost remains optional only if
measured needs justify RPC.

### Python client example

Install the optional HTTP dependency with `pip install 'agentrix[durable]'`.
Use typed `DurableStepInput` values; `handler_id` names a Rust-registered
handler, not a Python function or plugin:

```python
import asyncio
from agentrix.durable import AsyncDurableClient, DurableStepInput


async def main() -> None:
    async with AsyncDurableClient("http://127.0.0.1:8080") as client:
        created = await client.create_workflow(
            name="copy-value",
            steps=[
                DurableStepInput(
                    name="copy", handler_id="json.identity", input={"value": 42}
                )
            ],
        )
        workflow = await client.wait_for_workflow(created.id, timeout=30)
        outputs = await client.list_results(workflow.id)
        print(workflow.status, outputs[0].output)


asyncio.run(main())
```

For local execution, configure PostgreSQL and `AGENTRIX_EXECUTION_MODE=enabled`
before starting `cargo run -p agentrix-coordinator`. The example process only
registers `json.identity`; custom handlers require Rust registration and are
never loaded from submitted JSON.

## Versioning
Scenario `schema_version`, event `schema_version`, API `/v1`, SDK semantic versions. No breaking serialized field changes without migration/compatibility notes.

## Security
No arbitrary code in scenario YAML; redact trace data; no remote API without auth. Expose capability gaps when a framework bypasses tool interception.

## M2.5 managed model and retrieval API
The core SDK exposes provider-neutral contracts: `ModelRequest` contains a
model identifier, ordered typed messages, generation parameters, and optional
tool schemas; `ModelResponse` contains text, structured tool calls, and optional
usage. `RetrievalRequest` contains a query and `top_k`; `RetrievalResponse`
contains ordered document IDs/content, optional versions/scores, and JSON
metadata. Managed payloads are strict JSON, bounded to 256 KiB, and reject
unknown fields and non-finite numbers.

Providers and retrievers are registered explicitly on one `Agentrix` instance.
Each invocation receives that run's `ExecutionContext.models` and
`ExecutionContext.retrievers`; no global run context is used. Model and retrieval
calls share Agentrix's managed interaction sequence, per-run faults, call
limits, capture, replay, and regression. They do not create business effects.

```python
import asyncio
from agentrix import (
    Agentrix,
    DeterministicFakeProvider,
    FixtureRetriever,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetrievalDocument,
    RetrievalRequest,
    load_scenario,
)


async def answer(input_data, context):
    evidence = await context.retrievers.search(
        "policies", RetrievalRequest(query=input_data["query"], top_k=3)
    )
    if not evidence.documents:
        return {"decision": "insufficient_evidence", "citations": []}
    response = await context.models.generate(
        "offline",
        ModelRequest(
            model="policy-fixture-v1",
            messages=(ModelMessage(role="user", content=input_data["query"]),),
        ),
    )
    return {
        "decision": "answered",
        "answer": response.content,
        "citations": [doc.document_id for doc in evidence.documents],
    }


app = Agentrix()
app.register_agent("policy-agent", answer)
app.register_model_provider(
    "offline",
    DeterministicFakeProvider(
        {"policy-fixture-v1": ModelResponse(content="Fixture answer")}
    ),
)
app.register_retriever(
    "policies",
    FixtureRetriever(
        [RetrievalDocument(document_id="policy-v1", content="Fixture policy.")]
    ),
)
scenario = load_scenario("scenarios/examples/support-policy-grounded.yaml")
result = asyncio.run(app.run(scenario, record=True))
```

`FixtureRetriever` is deterministic local keyword-overlap retrieval; it is not a
vector database. OpenAI support is optional (`pip install 'agentrix[openai]'`)
and explicitly registered with `OpenAIProvider()`. The adapter reads
`OPENAI_API_KEY` from the environment, uses a configurable timeout, and defaults
to zero automatic retries. Set `AGENTRIX_MODEL_PROVIDER=openai` and
`AGENTRIX_OPENAI_MODEL=<model-id>` only to explicitly opt the reference CLI
plugin into live calls. Never put credentials in YAML or CLI arguments.

`OpenAIProvider` applies its retry bound to an injected official SDK client with
the SDK's per-call `with_options(max_retries=...)` interface. An injected client
without that interface is accepted only when `max_retries=0`; a requested retry
budget is never silently ignored. `ModelResponse.provider_model_id` is present
only when the response identifies the model selected by the provider. Successful
request IDs remain optional response metadata, and request IDs from typed
provider failures are carried in safe errors when supplied by the provider.

New model/retrieval captures use recording schema v2 and keep tool-only schema-v1
recordings readable. Schema v3 adds retrieval fault metadata; schema v4 records
provider-selected model IDs and provider request IDs on failed model calls. The
reader continues to support schemas v1 through v4. Strict replay matches
boundary kind, operation, identifier, canonical request, and ordered outcome; it
never consults registered provider or retriever implementations. Redacted
requests/responses are unavailable, not placeholders. Regression delegates to
this same replay cursor. Concurrent calls are sequenced by entry at the managed
boundary; concurrent scheduler ordering is not promised reproducible. Direct
provider, vector-store, or HTTP calls outside these APIs remain unobserved.

## M3.6 contract audit
M3.6 does not change the Rust `/v1` wire contract or the Python client's
submission semantics. Generic repository transition APIs are intentionally
restricted; cancellation, worker completion, and ambiguous-operation resolution
continue through their dedicated transactional routes. Python transport loss
while creating remains ambiguous and is never converted into a definite
failure or silently retried. Cross-language and remaining crash-boundary
evidence is tracked in `docs/M3_RELEASE_READINESS.md`.

## Worker control plane (M4.1)

The optional Rust `agentrix-worker` executable speaks `worker-protocol/v1` to
the Rust coordinator over HTTP/JSON. These endpoints require one coordinator-
configured `Authorization: Bearer <token>` credential; credentials are never
accepted in URLs. The worker has no PostgreSQL credentials or direct database
connection. The coordinator only exposes these routes when worker control is
enabled together with PostgreSQL persistence.

| Method | Route | Contract |
|---|---|---|
| `POST` | `/v1/workers/register` | Authenticated registration; returns the accepted generation and DB-time lease settings |
| `POST` | `/v1/workers/{worker_id}/heartbeat` | Authenticated generation- and sequence-checked heartbeat or stop status |
| `GET` | `/v1/workers?limit=50&offset=0` | Authenticated bounded worker inspection, ordered by registration time and ID |
| `GET` | `/v1/workers/{worker_id}` | Authenticated record inspection |
| `GET` | `/v1/workers/{worker_id}/events?limit=50&offset=0` | Authenticated lifecycle event page in event-sequence order |

The registration body includes `protocol_version`, logical UUID `worker_id`,
per-process UUID `instance_id`, `runtime_version`, `capabilities`, and optional
JSON `metadata`. Capability fields are runtime (`rust`), unique handler IDs,
unique supported protocol features, and `max_concurrency` (1–1024). M4.1 treats
all advertised capabilities as descriptive metadata; they do not authorize
handlers or cause task dispatch. The response includes accepted protocol and
IDs, `registration_generation`, heartbeat/lease milliseconds, server time,
lease expiration, and lifecycle status.

Heartbeats include protocol version, instance ID, generation, positive
monotonic sequence, status (`ACTIVE`, `DRAINING`, or `STOPPED`), and optional
bounded `health` JSON. Exact retransmission of the latest sequence and request
is acknowledged as `duplicate: true` without extending the lease. A conflicting,
older, skipped, expired, or stale-generation heartbeat is rejected (`409`);
workers must re-register when the server reports a stale generation. An
identical registration request from the same still-live instance is
idempotently acknowledged without extending its lease. Changed payload for
that instance conflicts; a second live instance for the same logical worker
conflicts. After expiry or stop, a replacement receives the next generation.

Lifecycle statuses are `REGISTERED`, `ACTIVE`, `DRAINING`, `EXPIRED`, and
`STOPPED`. `available` is computed from `ACTIVE` plus an unexpired database-time
lease, so delayed expiration scans do not report a stale lease as available.
The coordinator expires due registrations in bounded batches and persists
lifecycle events. Expiry means only that the lease elapsed; it does not prove
process death and never changes M3 workflow step leases.

UUIDs use lowercase hyphenated JSON strings and timestamps use UTC RFC 3339.
Page sizes are 1–100, offsets 0–100000. Standard error envelopes use stable
codes: `worker_unauthorized` (401), `invalid_worker_request` (400),
`worker_metadata_too_large` (413), `worker_not_found` (404), registration or
generation/sequence conflicts (409), and `persistence_unavailable` (503).
Worker requests accept additive JSON object members, but unknown protocol
versions and unsupported typed capabilities are rejected. Additive response
fields can be ignored by v1 consumers; a breaking wire change requires a new
protocol version.

Coordinator configuration: `AGENTRIX_WORKER_CONTROL_PLANE=enabled`,
`AGENTRIX_WORKER_AUTH_TOKEN` (32–4096 visible ASCII bytes, no whitespace),
`AGENTRIX_WORKER_HEARTBEAT_SECS` (1–199),
`AGENTRIX_WORKER_LEASE_SECS` (3–600),
`AGENTRIX_WORKER_EXPIRATION_SCAN_SECS` (1–60), and
`AGENTRIX_WORKER_MAX_METADATA_BYTES` (256–16384). Heartbeat must be less than
one third of the lease. Worker configuration also supports
`AGENTRIX_WORKER_ID`, `AGENTRIX_COORDINATOR_URL`,
`AGENTRIX_WORKER_AUTH_TOKEN`, `AGENTRIX_WORKER_HANDLER_IDS`,
`AGENTRIX_WORKER_MAX_CONCURRENCY`, `AGENTRIX_WORKER_METADATA`,
`AGENTRIX_WORKER_MAX_METADATA_BYTES`, `AGENTRIX_WORKER_REQUEST_TIMEOUT_SECS`,
`AGENTRIX_WORKER_SHUTDOWN_TIMEOUT_SECS`, `AGENTRIX_WORKER_RETRY_BASE_MS`, and
`AGENTRIX_WORKER_RETRY_MAX_MS`. The worker ID is logical identity; every
process start creates a distinct instance ID; the server issues the
registration generation; future step attempt IDs are unrelated.

The shared bearer credential is hashed for comparison and only its SHA-256
fingerprint is stored with registration metadata. The coordinator compares
fixed-size digests in constant time and does not log credentials. This is a
single shared local control-plane credential, not user/tenant identity or
per-worker credential isolation. The coordinator remains loopback-only. A
worker may use plaintext HTTP only to a loopback URL; non-loopback URLs require
HTTPS. Deployments remain responsible for TLS configuration and certificate
validation. No task claim, remote execution, or Python worker protocol is
provided in M4.1.

## Remote task execution (M4.2)

M4.2 adds authenticated remote execution using the additive `task_execution_v1`
feature in `worker-protocol/v1`. Registration-only M4.1 workers do not claim
tasks unless they advertise this feature. The coordinator still accepts
workflow requests through the existing Python durable API; set
`AGENTRIX_EXECUTION_MODE=remote` to persist submitted workflows as REMOTE.
`enabled`/`local` keeps the M3 in-process executor and existing workflows
default to LOCAL through the additive migration.

| Method | Route | Contract |
|---|---|---|
| `POST` | `/v1/workers/{worker_id}/tasks/claim` | Authenticated, generation-checked request; returns one assignment or `no_work_available` |
| `POST` | `/v1/workers/{worker_id}/tasks/{attempt_id}/start` | Marks handler invocation started under both lease checks |
| `POST` | `/v1/workers/{worker_id}/tasks/{attempt_id}/heartbeat` | Renews only the current step lease/fence; returns `renewed` or `lease_lost` |
| `POST` | `/v1/workers/{worker_id}/tasks/{attempt_id}/result` | Submits success or classified handler failure; returns a durable acknowledgment |

Every request uses the existing bearer authentication middleware and includes
`protocol_version: "worker-protocol/v1"`. The claim request includes the
registration generation and `max_tasks` (currently bounded to exactly one).
Capability IDs are read from the persisted registration, not trusted from the
claim body. Dispatch intersects those registered IDs with the coordinator's
compiled remote-pure handler registry. No task is returned if the worker is
inactive, the generation is stale, execution feature negotiation is absent,
the handler is unsupported, or the worker is at its registered concurrency
limit.

An assignment contains workflow/step/attempt UUIDs, handler ID, persisted JSON
input, stable step operation ID, attempt number, registration generation,
fencing token, PostgreSQL lease expiry, retry policy, and an advisory execution
deadline plus a remaining timeout budget. The worker uses a monotonic local
timer for that budget; client clocks do not authorize a commit. Result output
is bounded to 1 MiB. Inputs and unrelated workflow data are not included.

The coordinator performs candidate locking, sequential predecessor checks,
retry due-time checks, attempt creation, fence increment, and event append in
the M3 repository claim transaction. Local claims filter `execution_mode =
'LOCAL'`; remote claims filter `REMOTE`. Both claimers use row locking and
PostgreSQL time, preventing local/remote dual ownership. The worker must keep
both its registration lease and step lease valid. Result transactions validate
active registration ID/generation/auth fingerprint plus current attempt,
worker, fence, and unexpired step lease before committing.

Success bodies use `outcome: "succeeded"` plus JSON output. Failure bodies use
`outcome: "failed"`, a bounded sanitized code, and a typed error category. This
initial protocol only allows pure handlers, so no remote external-effect
evidence is accepted. M3 retries remain durable and use the persisted policy.
Unknown/ambiguous external operations remain blocked by M3's existing
attention/reconciliation state; M4.2 does not enable effectful remote handlers.

On result acceptance, workflow/step/attempt state, the event, and a receipt
fingerprint/acknowledgment are committed in one transaction. Repeating the
exact typed submission with the same active registration generation and fence
returns the saved acknowledgment with `duplicate: true`; it does not append an
event. A differing result for the attempt is `409 worker_result_conflict`.
Retries cannot use the receipt to bypass registration-generation or fencing
checks. The HTTP acknowledgment means PostgreSQL committed the accepted
submission; it does not itself assert an external effect.

The worker process opts into task execution with
`AGENTRIX_WORKER_EXECUTION_ENABLED=true`, which adds `task_execution_v1` to its
registration. Only handlers compiled into the worker can be configured, and
the coordinator must independently register the handler as remote-pure.
Current reference coverage includes `json.identity` and test-support
`test.delay`. Unknown handler IDs, untrusted Python code, arbitrary executable
payloads, effectful handlers, DAGs, and remote Python workers are unsupported
by M4.2; M4.3 adds a separately gated Python runtime.
`NEEDS_ATTENTION` is never claimable. Cancellation stops new claims and
invalidates active step fences; a worker observes loss on its next lease
heartbeat and must not submit a stale result.

M4.2 preserves the Python durable client contract; its remote execution path
does not add a Python worker API. M4.3 adds an independent Python worker using
the same protocol and persisted remote-workflow mode.

## Python remote workers (M4.3)

M4.3 extends `worker-protocol/v1` additively. Registration uses the existing
`POST /v1/workers/register` request with `capabilities.runtime: "python"`,
`python_execution_v1`, `task_execution_v1`, and locally registered `python.*`
handler IDs. Claim, start, step-heartbeat, result, and graceful-stop routes
remain the M4.2 authenticated routes. Python and Rust workers use the same
PostgreSQL claim transaction, registration generation, step lease, fencing
token, retry state, and idempotent result receipt.

The assignment adds `lease_heartbeat_interval_ms` so Python can renew step
leases at the coordinator's configured interval even when the worker
registration heartbeat interval differs. Older v1 assignments default this
optional additive field to 1,000 ms. Input preserves missing versus explicit
JSON `null`; outputs and errors use the same bounded v1 result envelope. A
Python worker sends no database credentials and never contacts PostgreSQL.

The coordinator must be in persistent `remote` mode and explicitly allow the
Python IDs in `AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST`. Worker capabilities
alone do not authorize dispatch. Python's registry rejects duplicate IDs and
all safety declarations other than `pure`; workflow JSON selects only an
identifier, never an import path or Python code. Unknown local handlers return
a structured permanent failure. No separate Python retry scheduler exists;
the coordinator applies the persisted M3 retry policy.

Operator launch uses `agentrix worker start --app trusted.module:factory`.
The module and factory are trusted local code selected by the process
operator. Core SDK imports do not require HTTPX; install `agentrix[worker]`.
Framework adapters are separately optional with `agentrix[langgraph]` or
`agentrix[langchain]`. The existing `AsyncDurableClient` API is unchanged and
continues to submit handler IDs and inspect authoritative Rust workflow state.

LangGraph compiled graphs and LangChain runnables are constructed locally and
wrapped as registered Python handlers. Each attempt gets an in-memory
Agentrix-managed simulation context when the adapter is used. It is not a
durable remote effect ledger and does not prove top-level agent purity. Graphs
with checkpointers, direct network/provider calls, or unmanaged tools are not
isolated, captured, or guaranteed replayable. Distributed attempts are not
merged into M2 recordings; no distributed replay or regression contract is
introduced. Python handler execution is at-least-once after lease recovery.
## M4.4 managed retrieval and evaluation
Vector adapters implement the existing async retriever contract and are
registered explicitly; they do not bypass the managed retrieval boundary.
Optional imports are independent. A retriever is constructed with an explicit
embedding provider and expected dimension. Requests bound top-k, document
content, metadata, and payload sizes. Query metadata filters use the common
adapter's scalar equality contract. The pgvector adapter is read-only; its
table identifier is validated and query values are parameterized.

The adapter preserves provider raw scores with score semantics and direction.
Chroma's default L2 space is squared Euclidean distance. Qdrant metric
semantics depend on collection configuration. pgvector exposes selected
distance or negative-inner-product operator values. These are not forced into
one comparable scale.

Retrieval metrics use explicit judgments. Duplicate IDs count once at their
first rank. Graded labels contribute their numeric gain to nDCG; positive
labels count as relevant for binary metrics. Unjudged results are assigned
zero gain/relevance, and no judgments yields unavailable metrics rather than a
synthetic score. Answer evaluation checks bounded citation membership,
required/forbidden literal facts, expected abstention, and explicit fixture
contradictions. It does not provide semantic entailment. Comparison reports
require explicit baseline/candidate evidence and preserve unavailable
categories; they do not replace M2 agent regression or durable run reports.

Answer JSON is limited to the managed payload size bound (256 KiB) and the
canonical JSON nesting limit (64); invalid or oversized values raise an error
rather than being truncated. The current Chroma, Qdrant, and pgvector adapters
wrap synchronous clients with `asyncio.to_thread`; cancellation stops waiting
but cannot forcibly interrupt an SDK call already running in its thread. Use
provider-side timeouts for remote clients where supported. Chroma closes only
the ephemeral client it creates; injected clients remain caller-owned.

Retrieval capture uses schema v3 fault metadata while retaining v1/v2 reader
support. Strict replay uses the existing sequential managed-interaction cursor.

## M4.5 observability inspection (locally accepted)

The coordinator exposes bounded inspection routes using the existing
loopback-only, unauthenticated workflow-read boundary. They do not broaden the
network bind policy:

- `GET /v1/workflows/{id}/timeline?limit=50&offset=0` returns a stable merge of
  persisted workflow events, attempt records, and diagnostic spans.
- `GET /v1/workflows/{id}/trace?limit=50&offset=0` returns diagnostic span
  summaries only.
- `GET /v1/workflows/{id}/metrics` returns per-workflow counts and means;
  unavailable timing values remain `null`, not fabricated zeroes.
- `GET /v1/workflows/{id}/explain` returns a deterministic reason backed by
  persisted events, attempts, or diagnostics, or `insufficient_evidence`.
- `GET /v1/workers?limit=50&offset=0` and
  `GET /v1/workers/{id}` provide authenticated worker inspection, including
  registration generation, capabilities, lease state, and active attempt
  count. The count is `null` in older additive responses when absent.
- `POST /v1/workers/{id}/diagnostics` requires worker authentication and binds
  each batch to its current generation, step attempt, fence, and operation ID.

Pages default to 50 records; existing page validation bounds the maximum.
Diagnostic summaries carry `recorded_at` from PostgreSQL ingestion. Their
`occurred_at` is null because the current client event does not carry a
verified occurrence timestamp. Workflow events and attempts retain their
persisted timestamps. Trace and timeline responses include completeness status,
reason codes, and known limitations. Reason codes distinguish no attempts,
no diagnostic spans, attempt/root coverage mismatches, worker-reported
incomplete capture, unknown capture completeness, and reported dropped events.
Known limitations explicitly identify facts the schema cannot establish:
exporter health, process death from lease expiry, unmanaged operation coverage,
distributed-recording linkage, and operation occurrence time versus database
receipt time. These response fields are additive and may be absent in older
responses. `complete` means all known attempts have attempt-root summaries,
each persisted batch reported capture complete, and no dropped count was
recorded. It is scoped to supported instrumentation and does not prove
arbitrary graph-node, network, or unmanaged-call coverage. Missing evidence is
never inferred as a successful operation. Retention defaults to 30 days and
deletes diagnostic spans only, in bounded batches; authoritative events and
effect evidence are not subject to this cleanup. Worker draining is not
implemented because the current protocol has no durable, versioned claim-pause
state. `operation_ref` is a one-way fingerprint, not the raw operation key.
See `docs/M4_OBSERVABILITY_ACCEPTANCE.md` for acceptance status.

## M5.1 developer console API

The local console consumes the existing coordinator routes for workflow detail,
steps, attempts, events, timelines, traces, metrics, explanations, health, and
version. M5.1 adds only bounded read endpoints needed to avoid browser-side
enumeration:

| Route | Contract |
|---|---|
| `GET /v1/workflows?limit=50&cursor=...&status=...&created_after=...&created_before=...&id=...` | Stable keyset-paginated workflow summaries. `limit` is bounded to 100; status, timestamps, and optional ID are validated. `next_cursor` is opaque and tied to the stable ordering. |
| `GET /v1/console/overview?window_seconds=86400` | Bounded-window state counts, recent summaries/failures, registered worker counts, and diagnostic activity. The window is capped at seven days; unavailable counts remain unavailable. |
| `GET /v1/console/workers?limit=50&offset=0` and `GET /v1/console/workers/{id}` | Bounded read-only worker projection with runtime, capabilities, generation, heartbeat/lease times, status, and active attempt count. Arbitrary worker metadata is omitted. This is separate from authenticated worker-control routes. |
| `GET /v1/console/evaluations?limit=50&cursor=...&operation=retrieval&status=ok&fault_injected=true` | Bounded safe feed of persisted retrieval/evaluation diagnostic spans with workflow/attempt/worker correlation and allowlisted fields. It does not synthesize cross-run scores. |

Workflow and console inspection routes inherit the coordinator's existing
loopback-only, unauthenticated local-user boundary. They do not provide tenant
isolation or hosted-user authentication. The Vite development/preview server
binds to loopback and proxies same-origin `/api` requests to a credential-free
loopback coordinator URL. Browser requests omit credentials; no worker token
is shipped to JavaScript. Do not expose the coordinator or proxy on a network.

RAG ranking metrics such as Recall@k, Precision@k, Hit Rate@k, MRR, and nDCG
are not persisted on the current distributed execution path, so the dashboard
shows them as “Not recorded.” The API exposes only the diagnostic retrieval,
fault, citation-check, and evaluation evidence that actually exists. CPU,
memory, queue depth, and global workflow-rate metrics are also unavailable.
See `docs/M5_CONTROL_PLANE_ACCEPTANCE.md` for implementation and browser
acceptance evidence.

## M5.2 workflow graphs and replay comparison

M5.2 adds dependency-aware workflow creation without changing the legacy
request contract. `POST /v1/workflows` accepts optional `depends_on` step-ID
arrays. When every step omits the field, the coordinator creates the existing
ordinal chain and may assign step IDs as before. When every step includes it,
including an empty array for roots, graph mode requires explicit unique step
IDs. Mixed presence is rejected. Dependencies must reference a different step
in the same request; self-edges, duplicate edges, missing references, cycles,
and oversized graphs fail validation before persistence. Graph definitions are
immutable after submission.

| Route | Contract |
|---|---|
| `GET /v1/workflow-handlers?limit=50&offset=0` | Bounded page of registered, mode-appropriate handler identifiers only; maximum page size 100. |
| `GET /v1/workflows/{id}/graph` | Persisted node IDs, names, ordinals, and prerequisite IDs only. Inputs, outputs, and diagnostic payloads are excluded. |
| `GET /v1/workflows/{id}/metrics` | One-workflow query-time aggregates derived from persisted attempts and retained diagnostic spans. Queue-wait and result-submission latency remain `null`; no cost estimate is provided. |

Dependency edges are readiness barriers, not data-flow expressions. Ready
steps are selected by stable ordinal, and the scheduler still allows only one
active step per workflow. A failed workflow cancels unstarted pending or
retry-wait steps under the existing fail-fast behavior. Existing workflows are
backfilled as ordinal predecessor chains.

The durable Python client validates the same graph shape and preserves the
difference between an omitted `depends_on` field and an explicit empty list.
The console does not expose worker credentials and continues to use the
unauthenticated loopback/local-user API boundary.

For M2 replay comparison, `agentrix regress <recording-id> --save-artifact`
atomically writes a schema-versioned, maximum-1-MiB `RegressionResult` under
`.agentrix/regressions/<regression-id>/regression.json`. Its default CLI output
and exit behavior are unchanged. The browser imports a user-selected local file
and validates its envelope; no HTTP artifact endpoint or PostgreSQL copy is
created. Imported M2 evidence remains separate from durable workflow traces.
Strict replay blocks only Agentrix-managed interactions; trusted agent code is
not sandboxed from direct network access.

See `docs/M5_STUDIO_ACCEPTANCE.md` for verified M5.2 implementation and limits.


## M7 local policy and approval API

Policy-bearing workflow creation extends the existing `POST /v1/workflows` JSON body with an optional `policy` object:

```json
{
  "schema_version": 1,
  "policy_id": "sensitive-ops",
  "version": 1,
  "default_decision": "DENY",
  "rules": [{"handler_id": "payment.refund", "decision": "REQUIRE_APPROVAL"}]
}
```

Workflow creation through the coordinator's operator route requires the local operator authority, whether or not the workflow includes a policy. The browser uses the short-lived HttpOnly operator session and CSRF protection; the Python durable client can use its separately configured `operator_credential`. Worker authentication remains separate. The coordinator stores the validated policy snapshot in PostgreSQL.

The implemented operator routes are all authenticated with the currently configured local operator credential and return `Cache-Control: no-store`:

| Route | Contract |
|---|---|
| `GET /v1/approvals?status=PENDING&limit=50&offset=0` | Bounded approval page; status accepts `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `SUPERSEDED`, or `ALL`. |
| `GET /v1/approvals/{id}` | Safe request/policy/audit projection plus workflow and step state, handler-dispatch evidence, and external-operation status. Raw input and operation keys are omitted. |
| `GET /v1/approvals/{id}/history?limit=50&offset=0` | Bounded persisted transitions for one approval. |
| `POST /v1/approvals/{id}/approve` | Requires `{"decision_id":"<uuid>","expected_version":1}`; actor identity is derived from the authenticated credential. |
| `POST /v1/approvals/{id}/reject` | Same body and authentication as approve. |
| `GET /v1/workflows/{id}/policy` | Authenticated persisted policy evidence. |

Approval changes are version checked and atomic. Unknown body fields, including a caller-supplied actor, are rejected. Missing authority produces a safe unavailable response; missing/invalid credentials produce a generic unauthorized response; stale, expired, rejected, superseded, or conflicting decisions return a conflict. `POST /v1/workflows/{id}/steps/{step_id}/resolve` additionally requires operator authentication for policy-bearing workflows. No route claims approval means execution or provider success.

## Real dashboard metrics

The existing `/v1/console/overview` response remains a compatibility projection;
its status counts are a current-state snapshot over workflows created during
the window and must not be interpreted as terminal activity. Real operational
metrics use the bounded `GET /v1/console/metrics?window_seconds=...&bucket_seconds=...`
contract, `GET /v1/console/health`, `GET /v1/console/attention`, and
`GET /v1/console/workflows`. Metrics are tied to one PostgreSQL
`as_of` and a bounded time window. Count series group terminal outcomes by
`completed_at`; latency uses persisted `workflow.started` events and terminal
timestamps; attempt-derived rates report their sample denominators. Null
percentiles/rates and unavailable gauges are distinct from successful measured
zero counts. Health responses report PostgreSQL/pgvector capability, optional
Redis state and polling fallback, and worker-runtime health without inventing
versions. Query parameter ranges, response bounds, and final response schemas
are tracked in [the real-metrics acceptance report](REAL_METRICS_ACCEPTANCE.md).

`GET /v1/workflows` remains the source for persisted recent-run rows and its
cursor/page bounds and stable sort order apply. Overview rows link to real
workflow IDs and then reuse the persisted graph, step, attempt, event, and
trace inspection routes. No aggregate route returns raw workflow input/output.

| Route | Contract |
|---|---|
| `GET /v1/console/metrics?window_seconds=86400&bucket_seconds=3600` | Max 30-day window and 256 buckets. One repeatable-read PostgreSQL snapshot with `as_of`, metric data-state/source/unit/availability/sample metadata, point-in-time gauges, and persisted time-series buckets. Percentages are in 0–100 units; insufficient percentile samples remain null. |
| `GET /v1/console/health` | Coordinator, PostgreSQL, pgvector, Redis, Rust-worker and Python-worker statuses. Redis failure reports polling fallback when PostgreSQL remains available. |
| `GET /v1/console/workflows?window_seconds=86400&as_of=...&status=FAILED&sort=completed_at_desc&limit=25&offset=0` | Bounded page and status/window filters, stable created/completed timestamp sorting, count and run IDs. Includes persisted start/duration and latest worker attribution when available. |
| `GET /v1/console/attention?window_seconds=86400&limit=10` | Bounded persisted attention items with evidence kind/ID and a deep-link target. Unsupported or unavailable evidence is not replaced with a synthetic alert. |

## Local Studio LLM labs

The optional loopback-only Python Studio owns these additive simulation and
evaluation routes; Rust durable execution remains authoritative for workflows.

| Route | Purpose |
|---|---|
| `GET /api/v1/evaluations/history?kind=...&limit=...&offset=...` | Bounded metadata-only index of supported local artifacts. It does not return prompts, answers, documents, or credentials and is not owner-scoped PostgreSQL dataset history. |
| `GET /api/v1/evaluations/rag-lab/capabilities` | Read trusted server embedding/provider availability; does not probe providers. |
| `POST /api/v1/evaluations/rag-lab` | Bounded corpus → retrieval → answer → deterministic checks. Requires a registered provider/model and explicit data-sharing acknowledgement. |
| `GET /api/v1/evaluations/rag-lab/{artifact_id}` | Read persisted value-minimized RAG evidence. |
| `GET /api/v1/evaluations/prompt-injection/cases` | Return registered Campaign C IDs and metadata only; attack payloads stay server-side. |
| `POST /api/v1/evaluations/prompt-injection` | Run 1–15 registered cases, max two concurrent calls, bounded timeout; requires server live-call opt-in and explicit acknowledgement. |
| `GET /api/v1/evaluations/prompt-injection/{artifact_id}` | Read persisted scan evidence containing hashes, indicators, usage, and durations. |

Request body, model registry, document/chunk, concurrency, operation-timeout,
and artifact-size bounds are enforced by the Studio service. New artifacts do not
include raw model answers or source text. A prompt-injection “no indicator
observed” status is a result of a narrow deterministic scan and does not
establish model resistance. Provider credentials never appear in browser
requests. These local Studio routes are not a multi-tenant API contract; see
`docs/LLM_CAPABILITIES_ACCEPTANCE.md` for evidence scope and setup.
