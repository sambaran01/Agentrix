# Module boundaries

| Module | First milestone | Owns | Does not own |
|---|---|---|---|
| `scenarios` | M1 | Schema, YAML parsing, validation | Running agents |
| `adapters` | M1 | Sync/async agent protocol, explicit registration, immutable execution context | Tool effects or arbitrary-call interception |
| `simulation` | M1 | Tool handlers, state, fault schedule, effect ledger | Assertions |
| `evaluation` | M1 | Deterministic assertions, evidence | Side effects |
| `runner` | M1 | Local invocation, run IDs, timeout/error classification, intermediate outcome | Schema definition, simulation, assertion evaluation |
| `reports` | M1 | Versioned JSON output and CLI summaries | Execution logic |
| `cli` | M1 | User commands, exit codes | Business logic |
| `recording` | M2 | Capture envelopes, sensitive-field filters | Durable scheduling |
| `replay` | M2 | Strict output substitution, divergence | Live fallback |
| `regression` | M2 | Baselines, comparisons, CI results | LLM judge authority |
| Rust `coordinator` | M3 | Durable workflow lifecycle, scheduling, dispatch, leases/fencing, retry/recovery, APIs | Agent-specific code and Python SDK |
| Axum backend API | M3 | Versioned workflow and worker HTTP/JSON endpoints | Agent execution |
| SQLx persistence | M3 | PostgreSQL transactions, events, checkpoints, migrations | Redis-authoritative state |
| Python `worker` | M3 | Agent/tool step execution and reporting over versioned HTTP/JSON | Scheduling and persistence truth |
| `tool_gateway` | M4 | Permissions, idempotency policy, approvals | UI-only authorization |
| `telemetry` | M5 | Traces/metrics export | Source of workflow truth |
| React `dashboard` | M5 | Query/display run data | Simulated metrics |
| Redis Streams coordination | M6 | Wake-up and delivery hints to Rust coordinator/workers | Durable records or authority |
| `telemetry` | M5 | OpenTelemetry from Rust and Python | Source of workflow truth |

## M1 dependency direction
`cli → runner → (adapters, simulation, evaluation, reports)`; `runner → scenarios`; no circular imports. Public SDK facade composes these modules. All runtime components accept typed interfaces and can be tested without a live LLM.

## Integration contract
An adapter receives input and registered tool handles, returns structured output, and may emit supported events. If an external framework bypasses the handles, declare the observation gap. Optional adapters must be separately installable.

## Persistence boundaries
M1/M2: Python-local atomic JSON artifacts and recordings. M3: Rust uses SQLx transactions and SQLx migrations against PostgreSQL state and event log. Large blobs may later move to object storage with references and retention rules. Redis Streams from M6 is coordination only.
