# API and CLI contracts (targets)

## Python SDK — M1
```python
import asyncio

from agentrix import Agentrix, ExecutionContext, JsonObject, load_scenario


async def support_agent(
    input_data: JsonObject, context: ExecutionContext
) -> JsonObject:
    return {"reply": f"Received: {input_data['message']}"}


app = Agentrix()
app.register_agent("support-agent", support_agent)
scenario = load_scenario("scenarios/examples/refund-timeout.yaml")
result = asyncio.run(app.run(scenario))
print(result.run_id, result.status, result.output)
```
The runner accepts sync and async callables with `(input_data, context)` arguments. `AgentOutput` is a JSON object. Optional `tool_handles` can be passed to `app.run(...)` and are exposed through the immutable execution context; M1.3 does not execute or simulate tools. `INVOCATION_SUCCEEDED` means only that the callable returned valid output. It is not `PASSED`; assertions, simulation, and reports are later M1 tasks. Agent adapters must use explicit handles for any future tool boundary; arbitrary Python or network calls are not intercepted.

M1.3 validates the full scenario before invocation, but does not apply its declared initial state or faults and does not evaluate its assertions.

## CLI milestones
| Command | Milestone | Exit behavior |
|---|---|---|
| `agentrix --help` | M1.1 | 0 |
| `agentrix validate <file>` | M1.2 | 0 valid, nonzero invalid |
| `agentrix test <file-or-dir>` | M1.7 | 0 all pass, nonzero any failure |
| `agentrix report <run-id>` | M1.6/1.7 | nonzero unknown ID |
| `agentrix replay <run-id>` | M2 | nonzero divergence/incomplete |
| `agentrix compare <a> <b>` | M2 | defined regression policy |
| `agentrix ui` | M5 | loopback only by default |

Support JSON output where appropriate and document stable error codes.

## M3 Rust/Axum HTTP API (candidate)
`POST /v1/workflows`, `GET /v1/workflows/{id}`, `POST /v1/workflows/{id}/cancel`, `GET /v1/workflows/{id}/events`, `GET /healthz`. All writes need explicit idempotency semantics; avoid assuming HTTP retries are safe.

## Worker protocol (M3 initial boundary)
Use versioned HTTP/JSON between the Rust coordinator and Python workers. Include claim/lease, heartbeat, step input, result, attempt ID, fencing token, error category, and effect metadata. Keep the protocol explicit and language-neutral. Tonic/Prost is an optional future RPC alternative only if measured requirements justify it; do not make it a prerequisite or add dependencies before implementation begins.

## Versioning
Scenario `schema_version`, event `schema_version`, API `/v1`, SDK semantic versions. No breaking serialized field changes without migration/compatibility notes.

## Security
No arbitrary code in scenario YAML; redact trace data; no remote API without auth. Expose capability gaps when a framework bypasses tool interception.
