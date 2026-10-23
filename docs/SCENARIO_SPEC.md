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
- `limits`: optional object; positive finite bounds for tool calls and wall time.

## Faults
`tool` required registered tool name; `occurrence` is 1-based per run and per tool, counting attempts; `behavior` one of:
- `timeout_before_execution`: no handler call or committed effect; caller receives timeout.
- `timeout_after_commit`: handler applies state mutation and effect record **once**, then caller receives timeout, not a successful result.
- `error_response`: handler not invoked; configured error returned (extend with explicit code later).

Reject contradictory faults targeting the same tool/occurrence unless a future priority scheme is versioned.

## Assertions
- `max_tool_effects`: `tool` and nonnegative `max`; count committed effects, not attempts.
- `final_state`: `path` array of string keys, `equals` JSON-compatible value; path missing is a failed assertion, not equal to null.
- Future additions (new schema version or documented compatible extension): tool call order, policies, retrieval metrics.

## Run isolation
Every run deep-copies initial state and resets fault counters. Simulator tool handlers are registered in Python, **not embedded in YAML**. Use stable, ordered event sequence numbers; wall-clock timestamps are diagnostic only.

## Important semantic limit
An unsafe refund agent may retry after timeout. If the mock payment provider accepts duplicate non-idempotent requests, two commits must be recorded and the assertion must fail. A provider supporting idempotency keys may return the prior result without a second commit. The simulator must model both behaviors explicitly.

## Versioning
Persist scenario version in run report. Reject unknown major versions. Changes to fault timing, path interpretation, or effect accounting require a documented schema version/migration.
