# M5.2 Developer Studio Design

## Intent

Implement the M5.2 scope already recorded in `ROADMAP.md`: workflow graph/DAG
editing, replay comparison, and persisted run metrics or cost estimates. The
M5.2 request for a simulation Testing Workbench is a different feature scope;
this design follows the repository roadmap selected by the user.

M5.2 extends the existing local developer console and Rust durable coordinator.
PostgreSQL remains the authority for durable workflows and their evidence. The
Python SDK remains the authority for local M2 recording, strict replay, and
regression comparison.

## Goals

- Let a developer author a bounded workflow dependency DAG and submit it as a
  new durable workflow.
- Preserve old workflow execution order and lifecycle behavior.
- Show strict M2 replay/regression comparison evidence in the console without
  conflating it with PostgreSQL durable-workflow traces.
- Use persisted attempt and diagnostic evidence for per-workflow metrics, with
  unavailable values remaining explicit.

## Non-goals

- No simulation or fault-injection workbench, arbitrary Python execution,
  browser-selected imports, shell commands, or test-suite scheduler.
- No edits to a workflow after it has been submitted; authoring changes create a
  new workflow run.
- No step output interpolation, conditional branches, checkpoints, or
  distributed replay of durable workflows.
- No parallel step execution in this milestone. A DAG determines readiness and
  a stable topological order, while the coordinator retains its existing limit
  of one active step per workflow.
- No cost estimates. PostgreSQL does not persist model token usage or a
  versioned provider/model pricing source; duration is not a valid cost proxy.
- No hosted multi-user service, public bind, or production-readiness claim.

## Existing contracts

- `POST /v1/workflows` accepts workflow JSON and an ordered `steps` array.
- `workflow_steps.ordinal` is the stable presentation/tie-break order. The
  scheduler currently requires each lower ordinal step to complete first and
  permits only one active attempt per workflow.
- `GET /v1/workflows/{id}/metrics` aggregates persisted attempts and diagnostic
  spans. Queue-wait and result-submission latency are explicitly unavailable.
- Python `Agentrix.regress(recording_id)` strictly replays one M2 recording and
  compares supported evidence with its source run report. Assertion and final
  state evidence remain unavailable; replay only blocks live calls through the
  Agentrix-managed boundary.
- M2 recordings and regression results are local SDK artifacts, separate from
  the durable PostgreSQL workflow event/trace model.

## Existing SDK/API capability mapping

| M5.2 surface | Existing capability | Planned use and boundary |
|---|---|---|
| Workflow graph authoring | Rust `POST /v1/workflows`; Python `DurableWorkflowInput`; registered handler IDs and retry policies | Add dependency edges to the durable definition and client. The UI authors a new immutable run; it does not edit an existing workflow or supply code. |
| Workflow graph inspection | Rust workflow steps and persisted workflow/attempt events | Add a bounded graph projection of persisted node IDs and dependency edges; keep authoritative step status in the existing step API. |
| Replay comparison | Python `Agentrix.regress(recording_id)` and value-free `RegressionResult`; CLI `agentrix regress --json` | Add an opt-in versioned artifact save flag and a browser file-import view. Browser import reads evidence only and never runs an agent. |
| Persisted metrics | `GET /v1/workflows/{id}/metrics`, aggregated from PostgreSQL attempt and diagnostic rows | Reuse the current per-workflow values and preserve null for missing timestamps. Do not add global rates or cost derived from unsupported data. |

## Design

### Workflow graph authoring and execution

The authoring screen maintains a local draft of step IDs, handler IDs, JSON
inputs, retry policies, and prerequisite edges. A draft is submitted once to
`POST /v1/workflows`; the existing immutable workflow run is then inspected by
its stable ID. No existing run is mutated.

The request adds an optional `depends_on` list to each step, referencing step
IDs in the same request. For backward compatibility, omission on every step
means the legacy ordered chain. Explicit presence on every step (including an
empty list for a root) means graph mode. A request that mixes omitted and
present dependency lists is rejected. This lets a graph express multiple roots
without changing old client behavior. Graph mode requires an explicit ID for
every node; the legacy format retains server-generated IDs. Empty metadata-only
workflows retain their current behavior, while executable workflows still
require at least one step. Validation rejects duplicate step IDs, missing or
cross-workflow references, self-dependencies, duplicate edges, cycles, and
graphs above the existing 256-step limit. Existing handler allowlisting, JSON
validation, request-size bounds, and retry-policy checks remain enforced
server-side.

Dependencies are readiness barriers only. A node is eligible after all its
predecessors complete. Each node has explicit JSON input; predecessors' outputs
are not implicitly passed to it. Among ready nodes, the coordinator selects by
ordinal, preserving deterministic tie-breaking. Only one active step in a
workflow is allowed in M5.2. On a failed step, the current fail-fast behavior
remains: the workflow becomes terminal and unstarted steps are cancelled.

A schema migration adds same-workflow dependency edges. Existing workflows are
backfilled as predecessor chains in ordinal order, so their prior serial
execution is unchanged. A graph with no supplied edges is interpreted as the
legacy ordered chain; callers must explicitly supply dependency lists to use
non-linear topology. The API and Python durable client expose dependency
evidence so detail views show the submitted graph, not a graph inferred from
execution timestamps.

The UI provides keyboard-accessible add/remove edge controls and an equivalent
ordered step list. A visual graph supplements that list; drag-and-drop is not
the only interaction. Handler identifiers come from a bounded safe registry
projection or are validated by the coordinator before submission. The browser
never receives worker credentials.

The safe registry projection is `GET /v1/workflow-handlers?limit=50&offset=0`;
it returns handler identifiers only, with a maximum page size of 100. Persisted
workflow graph inspection uses `GET /v1/workflows/{id}/graph` and returns node
identity/order plus dependency IDs, not step inputs or outputs.

### Replay comparison

The console presents versioned, value-free regression evidence produced by the
existing Python `Agentrix.regress` API. M2 recordings, source run reports, and
regression comparisons remain in the local `.agentrix` artifact tree, not
PostgreSQL. The UI labels these as local M2 artifacts and never merges them into
durable workflow timelines.

Comparison evidence includes the recorded outcome, evidence categories,
provenance, bounded differences, and unavailable evidence. The UI does not
show raw prompts, documents, tool arguments, or model responses. `MATCH` does
not imply assertion re-evaluation or reconstructed final state. Strict replay
continues to execute trusted registered Python agent code and is not an OS or
network sandbox.

The implementation plan must choose the smallest integration path that keeps
the Rust coordinator from loading or executing Python code. Any local Python
bridge must bind to loopback, accept only canonical recording IDs, use fixed
server-owned artifact roots, reject arbitrary paths/imports/code, bound request
and result sizes and concurrent replay operations, and persist typed comparison
results atomically. The bridge must expose no worker token and must not claim
that direct network calls from trusted agent code are blocked.

The chosen first integration is an opt-in `agentrix regress --save-artifact`
flag that writes a schema-versioned, bounded `RegressionResult` envelope under
the fixed local `.agentrix/regressions/` root. The console imports that JSON via
a user-selected local file. It does not invoke the CLI, execute Python, or
persist imported content in browser storage.

### Persisted metrics and cost availability

Use the existing per-workflow metrics route and PostgreSQL attempt/diagnostic
records. Metrics remain per-workflow query-time aggregates over persisted
source evidence; they are not a new materialized time-series store. M5.2 may
add workflow duration from persisted creation/completion timestamps, with
`null` until a terminal timestamp exists. Queue-wait and result-submission
latency remain unavailable because their boundaries are not recorded.

Cost estimates remain unavailable. Token usage is not persisted in the durable
diagnostic schema and no versioned provider/model pricing catalog exists. The
console must not infer cost from span duration, model name, or call count.

## Security and compatibility

- Keep the coordinator and any local artifact bridge bound to loopback.
- Treat all submitted graph JSON as untrusted; validate it in Rust before
  persistence and again in the Python durable client model.
- Do not accept executable code, import paths, filesystem paths, or arbitrary
  handler implementations in the graph API.
- Keep step IDs and dependency edges workflow-scoped by database constraints.
- Keep graph dependencies immutable after workflow creation so attempts,
  fencing, retries, cancellation, and event history remain authoritative.
- Preserve the separate M2 artifact trust boundary and existing redaction
  behavior.
- Do not change Chroma vulnerability status or add audit exceptions.

## Acceptance evidence

- PostgreSQL migration test verifies old workflows retain their predecessor
  chain and the new dependency constraints.
- API tests cover valid DAGs, cycle/self/missing/duplicate/cross-workflow edge
  rejection, malformed payloads, bounds, and immutable submitted graphs.
- Process acceptance verifies prerequisites gate step eligibility and the
  coordinator retains at most one active step per workflow.
- UI tests verify graph/edge editing, keyboard operation, serialization,
  stable node order, and status/timeline display from authoritative workflow
  evidence.
- Replay comparison tests exercise actual SDK-generated regression artifacts,
  including `MATCH`, divergence/regression, and unavailable evidence, without
  exposing compared values or merging M2 artifacts into PostgreSQL traces.
- Metrics tests preserve null-vs-zero behavior and verify that cost remains
  unavailable.
- Rust/Python/frontend regression checks and the existing M5.1 browser
  acceptance remain passing.

## Open point for design review

The repository roadmap uses the phrase “workflow graph/DAG editing,” while the
current engine is serial. This design interprets it as dependency-aware DAG
readiness with deterministic serial dispatch, not parallel branch execution.
Parallelism, output interpolation, and conditional branches remain future
scope unless the roadmap is deliberately revised.

The dependency-field presence rule is a compatibility call: all fields omitted
preserve legacy ordering; all fields present enable explicit graph roots and
edges; mixed requests fail validation. If this interpretation is wrong, the
wire format and older-client behavior would need to change.
