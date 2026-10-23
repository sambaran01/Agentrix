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
result = asyncio.run(app.run(scenario))
print(result.run_id, result.status, result.output, result.effects)
```
The runner accepts sync and async callables with `(input_data, context)` arguments. `AgentOutput` is a JSON object. M1.3's optional `tool_handles` argument remains available; M1.4 adds `context.tools.call(...)` for async agents and `context.tools.call_sync(...)` for sync agents. Tools are registered in Python with strict Pydantic argument models. `app.register_reference_tools()` adds deterministic order lookup and refund handlers; `idempotent_refunds=True` enables per-run key deduplication. `ExecutionResult` exposes final `status`, `invocation_outcome`, typed `assertions`, `simulation_state`, committed `effects`, ordered `events`, and `report_path` when persistence succeeds. Pass `report_dir=...` to `Agentrix` to select a local report root in tests or applications; the default is `.agentrix/runs/`.

`status` is the final scenario outcome (`PASSED`, `FAILED`, `ERROR`, or `TIMED_OUT`); `invocation_outcome` separately records whether agent execution succeeded, failed, timed out, or never started. A valid completed invocation passes only when every configured assertion passes. Assertions are collected from partial state/effect evidence on errors or timeouts, but cannot promote those runs to `PASSED`. The version-1 report is written atomically to `.agentrix/runs/<run-id>/report.json`; reports are size-bounded and redact sensitive values. If persistence fails after an otherwise `PASSED` or `FAILED` run, the result becomes `ERROR` with `report_error` and no report path. Agents can catch `ToolTimeoutError`, `SimulatedServiceError`, and `ToolCallLimitError` from the explicit simulation boundary. Arbitrary Python or network calls are not intercepted. A reused idempotency key with different validated arguments fails; keys are scoped to a tool and one run.

M1.5 creates a fresh fault schedule and invocation budget per run. Fault occurrences count handler attempts; tool-call limits count invocations through the registered boundary. M1.6 evaluates actual committed effect records and strict final-state values, then persists the typed result in a redacted version-1 JSON report. No scenario execution or report retrieval CLI is added until M1.7.

## CLI milestones
| Command | Milestone | Exit behavior |
|---|---|---|
| `agentrix --help` | M1.1 | 0 |
| `agentrix validate <file>` | M1.2 | 0 valid, nonzero invalid |
| `agentrix test <scenario.yaml>` | M1.7 | 0 `PASSED`, 1 assertion `FAILED`, 2 invalid input/execution/timeout/report error |
| `agentrix report <run-id>` | M1.7 | 0 report displayed, 2 unsafe/missing/malformed/unsupported report |
| `agentrix replay <run-id>` | M2 | nonzero divergence/incomplete |
| `agentrix compare <a> <b>` | M2 | defined regression policy |
| `agentrix ui` | M5 | loopback only by default |

`agentrix report <run-id> --json` prints the validated, redacted schema-v1 JSON report. Both report commands accept `--runs-dir` to select an artifact directory; the default is `.agentrix/runs`.

The CLI resolves `scenario.agent` only through the installed `agentrix.agents` entry-point group. An entry point loads a synchronous registration callable accepting an `Agentrix` instance; it must use `app.register_agent(name, callable)` and explicitly register required simulated tools through the SDK. Only the selected entry point is loaded. This is an extension mechanism, not a Python sandbox: installed agent packages execute with the user's privileges and must be trusted. SDK users can continue to register agents directly without package metadata.

`agentrix validate` does not resolve or import an agent. The `test` command validates YAML first, then resolves the exact entry point matching `scenario.agent`, runs locally, persists the report, and displays redacted report evidence. No arbitrary expressions, imports, or code are read from YAML.

## M3 Rust/Axum HTTP API (candidate)
`POST /v1/workflows`, `GET /v1/workflows/{id}`, `POST /v1/workflows/{id}/cancel`, `GET /v1/workflows/{id}/events`, `GET /healthz`. All writes need explicit idempotency semantics; avoid assuming HTTP retries are safe.

## Worker protocol (M3 initial boundary)
Use versioned HTTP/JSON between the Rust coordinator and Python workers. Include claim/lease, heartbeat, step input, result, attempt ID, fencing token, error category, and effect metadata. Keep the protocol explicit and language-neutral. Tonic/Prost is an optional future RPC alternative only if measured requirements justify it; do not make it a prerequisite or add dependencies before implementation begins.

## Versioning
Scenario `schema_version`, event `schema_version`, API `/v1`, SDK semantic versions. No breaking serialized field changes without migration/compatibility notes.

## Security
No arbitrary code in scenario YAML; redact trace data; no remote API without auth. Expose capability gaps when a framework bypasses tool interception.
