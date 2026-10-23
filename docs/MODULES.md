# Module boundaries

| Module | First milestone | Owns | Does not own |
|---|---|---|---|
| `scenarios` | M1 | Schema, YAML parsing, validation | Running agents |
| `adapters` | M1 | Sync/async agent protocol, explicit registration, immutable execution context | Tool effects or arbitrary-call interception |
| `simulation` | M1.4–M1.5 | Explicit tool registry, per-run state, fault schedule, invocation budget, lifecycle events, effect ledger, idempotency | Assertion evaluation |
| `evaluation` | M1.6 | Pure deterministic assertion evaluation and typed evidence | Side effects, status classification |
| `runner` | M1 | Local invocation, run IDs, simulation session/context, timeout/error classification, assertion integration, final status | Schema definition, assertion rules |
| `reports` | M1.6–M1.7 | Redacted versioned JSON report contracts, atomic bounded persistence, safe schema-checked reads | Execution logic, command rendering |
| `cli` | M1–M2.3 | `validate`, `test`, `report`, `replay`, `regress`, trusted agent plugin discovery, exit codes | Business logic |
| `recording` | M2.1 | Opt-in managed-tool capture including agent input, versioned envelopes, canonical JSON, redaction, atomic bounded storage | Calls outside registered Agentrix boundaries; replay |
| `replay` | M2.2 | Replay-only tool boundary, canonical sequence matching, typed divergence and unavailable results | Simulation, live handlers, effects/state reconstruction |
| `regression` | M2.3 | Strict-replay evidence comparison and drift results | Historical effect recommits, assertion/state reconstruction, LLM judge authority |
| `integrations.langgraph` | M2.4 | Optional compiled-graph adapter and per-run LangChain tool wrappers | Core dependency, simulation, capture/replay engines, interception of unmanaged calls |
| `managed` | M2.5 | Provider-neutral model/retrieval contracts, optional OpenAI adapter, deterministic fake provider and fixture retriever, per-run faults/limits/capture | Business-effect ledger, external-call interception, replay engine |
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
`cli → (plugins, reports, runner, recording, replay)`; `runner → (adapters, simulation, managed, evaluation, reports, recording, replay, scenarios)`; simulation and managed services write through a narrow per-run capture interface; no circular imports. The CLI loads only the selected trusted `agentrix.agents` registration entry point; plugins use the public SDK to register their agent, tools, providers, and retrievers. Simulation owns business state/effects; `managed` owns provider-neutral inference/retrieval contracts, call faults/limits, and run-scoped wrappers. Evaluation consumes snapshots without side effects. Recording schema v2 tags model/retrieval operations; replay consumes them via the same strict ordered cursor and never consults live registries. Public SDK facade composes the modules. All required CI examples use offline deterministic providers and local fixtures.

## Integration contract
An adapter receives input and registered tool handles, returns structured output, and may emit supported events. If an external framework bypasses the handles, declare the observation gap. Optional adapters must be separately installable.

## Persistence boundaries
M1/M2: Python-local atomic JSON artifacts and recordings. M3: Rust uses SQLx transactions and SQLx migrations against PostgreSQL state and event log. Large blobs may later move to object storage with references and retention rules. Redis Streams from M6 is coordination only.
