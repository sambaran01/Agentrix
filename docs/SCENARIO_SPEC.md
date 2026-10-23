# Scenario specification — v1 (proposed M1 contract)

## Principles
YAML is authoring format; validate into strict Pydantic v2 models. JSON-compatible values only. Unknown top-level and typed nested fields rejected (`extra=forbid`). Reject duplicate YAML mapping keys, unsafe YAML tags, excessive file sizes/depth, and unsupported schema versions. Never evaluate arbitrary expressions from YAML.

The M1.2 loader accepts one UTF-8 YAML document up to 1 MiB with collection nesting up to 64 levels. YAML aliases are rejected so validated values remain bounded JSON trees without shared or cyclic references. See ADR-010 for these parser limits.

## Example
```yaml
schema_version: 1
id: refund-timeout-001
agent: support-agent
input:
  message: "Refund order #123"
simulation:
  initial_state:
    orders:
      "123":
        paid: true
        refunded: false
  faults:
    - tool: refund_order
      occurrence: 1
      behavior: timeout_after_commit
assertions:
  - type: max_tool_effects
    tool: refund_order
    max: 1
  - type: final_state
    path: ["orders", "123", "refunded"]
    equals: true
limits:
  max_tool_calls: 20
  timeout_seconds: 30
```

## Top-level fields
- `schema_version`: required integer, exactly `1`.
- `id`: required stable nonempty slug.
- `agent`: required registered agent name.
- `input`: required JSON-compatible object.
- `simulation`: required object, containing `initial_state` object and optional `faults` list.
- `assertions`: required nonempty list of typed discriminated unions.
- `limits`: optional object; positive bounds for tool, model, retrieval, and wall-time limits. `max_model_calls` and `max_retrieval_calls` count each request crossing their managed boundary, including injected failures and calls rejected after the limit; direct unmanaged provider/retriever calls are outside these budgets.

For the CLI, `agent` selects an installed Python registration function from the `agentrix.agents` entry-point group by exact name. `validate` checks only the scenario contract; it does not import or resolve this plugin. SDK applications retain explicit in-process `register_agent()` semantics. Scenario YAML never contains a module path or Python expression.

`max_tool_calls` counts every non-empty tool-name request made from the run's owning execution context through `context.tools.call(...)` or `call_sync(...)`, not handler attempts. Successful calls, invalid-argument/unknown-tool calls, idempotent replays, and injected faults all consume one invocation. An over-limit request still records its invocation and a `tool.error`, but does not start an attempt or handler. Calls made outside the registered tool interface, including direct network calls by agent code, are not intercepted or covered by this limit.

## Faults
`tool` names a tool registry entry to target at run time; `occurrence` is 1-based per run and per tool, counting handler attempts; `behavior` is one of:
- `timeout_before_execution`: record invocation and attempt, skip the handler, commit no effect, and raise a typed timeout error to the agent.
- `timeout_after_commit`: execute the handler; after a successful outcome, commit its actual state/effects before emitting a timeout error and suppressing the success response. Read-only success has no effect to commit. A handler failure remains a handler failure and does not invent an effect.
- `error_response`: record the attempt, skip the handler, commit no effect, and raise a typed simulated service error.

An attempt is counted when a registered tool dispatch begins, including attempts skipped by a configured fault. Invalid arguments, unknown tools, and idempotent cache hits do not dispatch attempts. Agent retries are separate attempts. Fault rules are run-local and counters reset for every run. Reject contradictory faults targeting the same tool/occurrence unless a future priority scheme is versioned.

Schema v1 also accepts `target_type: model` and `target_type: retriever`.
Model behaviors are `provider_timeout`, `provider_error`, `rate_limit`,
`malformed_output`, and `empty_response`; retrieval behaviors are
`retrieval_timeout`, `empty_results`, `partial_results`, `stale_document`,
`malformed_response`, and `backend_error`. Their 1-based occurrence counters are
per registered provider/retriever identifier and run. Faults never fabricate a
provider response or a missing source document. `empty_response` and
`empty_results` are explicit injected observations, and `stale_document` uses
only an explicitly registered stale fixture. `partial_results` returns the
first floor-half of the fixture response; a one-document response therefore
produces an empty subset, while remaining distinct in the recording from an
injected `empty_results` fault. Model inference/retrieval are not business
effects.

## Assertions
- `max_tool_effects`: `tool` and nonnegative `max`; count committed effects, not attempts.
- `final_state`: `path` array of string keys, `equals` JSON-compatible value; path missing is a failed assertion, not equal to null.
- `final_output`: compare a nested structured agent-output path with a JSON value.
- `citations_supported`: check that output citation IDs occur among documents observed through the managed retrieval boundary. This validates references only; it does not prove factual grounding or semantic correctness.
- Assertion comparison is recursive and type-strict: `true`, `1`, and `1.0` are distinct values. No coercion or expression evaluation is performed.
- A run is `PASSED` only when the agent returns valid JSON output and every assertion passes. Assertion results on an error or timed-out run remain diagnostic and cannot make the run pass.
- Future additions (new schema version or documented compatible extension): tool call order, policies, retrieval metrics.

## Run isolation
Every run deep-copies initial state. Simulator tool handlers are registered in Python, **not embedded in YAML**, and each session has its own state, effect ledger, events, idempotency cache, fault schedule, attempt counters, and invocation budget. Use stable, ordered event sequence numbers; wall-clock timestamps are diagnostic only if added later. A timeout event alone is not evidence that an effect committed; inspect the effect ledger and event sequence.

## Important semantic limit
An unsafe refund agent may retry after timeout. If the mock payment provider accepts duplicate non-idempotent requests, two commits must be recorded and the assertion must fail. A provider supporting idempotency keys may return the prior result without a second commit. The simulator must model both behaviors explicitly.

## Versioning
Persist scenario version in run report. Reject unknown major versions. Changes to fault timing, path interpretation, or effect accounting require a documented schema version/migration. Managed model and retrieval payloads are strict JSON and bounded to 256 KiB; model message/tool counts and retrieval result counts are bounded as well.
