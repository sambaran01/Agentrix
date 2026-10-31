# M11 Execution Contracts

## Current execution boundary (audited 2026-10-31)

The Rust coordinator owns workflow/run state in PostgreSQL. A workflow submission
creates an immutable run with up to 256 steps. `workflow_step_dependencies`
controls readiness; the scheduler executes at most one step from a run at a time.
Workers receive one JSON input in `TaskAssignment`, return one JSON output, and
the coordinator commits output only after validating the current worker lease,
fencing token, attempt, and M7 authorization. Redis is a wake-up hint; PostgreSQL
is authoritative.

The current worker contract does not transmit predecessor outputs. Existing step
inputs are explicit JSON. Python remote handlers are allowlisted and pure. The
Python SDK already has managed model/retriever registries and offline replay
primitives, but none is instantiated by the durable worker path. The encrypted
provider vault is protected by the local operator session, but durable worker
assignments have no credential reference or resolver. Effectful tool approval
must remain in the coordinator's existing policy and approval path.

The Studio graph currently serializes visual edges as `depends_on`. Draft
positions are browser-only and the create API produces immutable executions,
not editable server-side workflow revisions.

## Versioned typed input bindings (implemented slice)

M11 extends step input without reinterpreting legacy strings or JSON values.
Only the following exact object is a binding, and only its version `1` form is
recognized:

```json
{
  "$agentrix_ref": {
    "version": 1,
    "source": { "kind": "workflow_input", "path": ["question"] },
    "expected_type": "string"
  }
}
```

Upstream outputs use `{"kind":"step_output","step_id":"<UUID>","path":[...]}`.
Paths are arrays of object keys or decimal array indexes. An empty path selects
the complete JSON value. `expected_type` is optional and, when supplied, must be
one of `null`, `boolean`, `number`, `string`, `array`, or `object`; the runtime
rejects a mismatch rather than coercing it. References to steps must name an
explicit dependency of the consuming step. This intentionally uses a direct
edge as the data authorization and ordering boundary.

Bindings are resolved by the trusted coordinator inside the claim transaction
from the immutable workflow input and completed dependency outputs belonging to
the same run. Resolution is recursive through JSON arrays and objects and never
evaluates code. A missing path, unfinished dependency, invalid reference,
payload over 1 MiB, or JSON nesting over 64 levels fails closed. A resolution
failure marks the step and workflow failed with a sanitized error code instead
of repeatedly offering the step to workers. The resolved input is stored on the
specific attempt and returned in that attempt's worker claim, so retries and
lease recovery remain scoped to the same immutable run context. Legacy
workflows containing ordinary strings or other objects execute as before.

## Workflow and execution versions

- Existing create requests remain accepted; omitted binding objects retain
  their old literal meaning.
- Each binding carries its own schema version. Unknown versions and unknown
  binding fields are rejected.
- Execution records remain immutable snapshots. Editing a Studio draft must not
  mutate a historical run.
- Workflow definitions/revisions are not yet persisted server-side; this is a
  remaining M11 contract gap until draft CRUD and optimistic revision checks are
  implemented.

## Node/provider contracts

- A worker handler is executable only when it is registered and allowlisted by
  the coordinator and advertised by an authenticated worker.
- `python.*` remote handlers are currently declared pure. Arbitrary shell,
  network, or effectful tool handlers are not permitted by this contract.
- BYOK execution must resolve an owner-scoped credential reference server-side;
  secrets must never enter workflow JSON, worker-visible logs, traces, replay
  artifacts, or browser responses. The current durable worker protocol has no
  such resolution contract yet. `workflow_runs` stores no owner credential ID,
  and `TaskAssignment` contains no credential reference. A generic worker
  secret endpoint would not establish owner or active-attempt authorization.
- Managed SDK model/RAG sessions and strict offline replay remain distinct from
  durable coordinator execution until an explicit adapter and persisted
  interaction evidence are added.

### Current worker/provider audit (2026-10-31)

The coordinator exposes handler IDs from its configured local/remote-safe
registries. Remote Python eligibility is the intersection of the authenticated
worker's advertised `python.*` handlers and the explicit
`AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST`. The Python `WorkerRegistry` accepts
only `PURE` handlers, and the coordinator claim path forces remote Python retry
safety to `PURE`. A real provider call is effectful: lease loss after the
provider accepts a request can repeat that call. Durable LLM execution needs a
persisted external-call intent/result or a fail-closed unknown-outcome policy
before a provider handler can safely be advertised.

The existing `GroqProvider` adapter uses the Groq OpenAI-compatible API, accepts
an injected client, uses the existing local rate limiter, captures request IDs
and usage, and rejects empty visible completions without a tool call or
refusal. The adapter and Studio's live-call gate are not wired into the durable
Rust coordinator/Python worker path. No Groq inference was made.

An offline fixture registry now exists at
`agentrix.worker.agent_nodes.build_deterministic_agent_registry`. It supplies
pure handlers for workflow input, safe prompt-template rendering, deterministic
LLM fixture output through `ModelProviderRegistry`, and workflow output. The
fixture model and response are chosen by trusted worker setup, not workflow
payload. These IDs are not in the running coordinator's configured allowlist;
this is unit-level worker evidence, not a claim of coordinator-backed node
execution or BYOK support.

## Events, output, and replay

Step state, output, attempts, approvals, and append-only execution events are
persisted in PostgreSQL. The existing step result API returns actual output.
Strict Python SDK replay is offline and fails on incomplete recordings, but it
does not replay arbitrary durable coordinator runs. No claim of durable strict
replay is made until coordinator execution interactions have a versioned capture
and replay boundary.

## Remaining implementation gaps

1. Durable server-side workflow draft/revision storage and snapshot submission.
2. A UI for selecting typed mappings and node-level execution inspection.
3. Secure vault-to-provider execution integration for registered model nodes.
4. Durable RAG node adapter using the existing BGE/pgvector service.
5. Coordinator-authorized effectful tool contract with durable M7 approval.
6. Durable execution recording/replay and UI evidence integration.
7. Server-side workflow draft/revision storage and immutable snapshot submission.
8. Real PostgreSQL, worker-process, and browser acceptance for executable AI
   workflows. The current dataflow and vault integration suite passes against
   the isolated test database, but does not execute an LLM worker node.
