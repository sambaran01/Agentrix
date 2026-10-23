# Simulation and fault injection

## M1 design
The M1 simulator remains a Python-local component, separate from the future Rust durable coordinator. It is an isolated, in-memory state store plus registered typed tool handlers. Each test run receives a deep copy of initial state. Handlers receive validated arguments and an execution context; they return a response and may append committed effects through a controlled ledger API.

## Required accounting
Maintain separate records for:
- Invocation (agent intent)
- Attempt (dispatch)
- Effect commit (accepted state mutation)
- Response/error delivered to caller

Effects need stable `effect_id`, tool name, invocation/attempt IDs, idempotency key if present, and structured state change metadata.

## Fault schedule
Match by tool and 1-based attempt occurrence. Fault application must be deterministic and documented:
- `timeout_before_execution`: skip handler and effect; raise timeout.
- `timeout_after_commit`: execute handler and commit its effect, then suppress success response and raise timeout.
- `error_response`: fail before handler, no effect.
Reject ambiguous overlapping rules.

## Idempotency models
A non-idempotent refund handler commits on each successful dispatch; an idempotent handler keys by `(tool, idempotency_key)` and returns the prior outcome without another commit. Tests must demonstrate both. A timeout does not imply rollback.

## RAG simulation (M2+)
Expose retrieval results as tool responses with document IDs, ranks, metadata, and controlled irrelevant/empty results. Do not embed a vector database into the core simulator.

## Isolation and limits
No scenario-provided executable code; no uncontrolled network from registered simulator tools. Cap run time, tool calls, serialized payload size, and event count. A plain callable agent may still make unregistered external calls; report that limitation until isolation is enforced.

## Tests
State reset; attempt occurrence; fault overlap rejection; after-commit ordering; duplicate-effect detection; idempotency key behavior; no-effect before-execution timeout; handler exceptions.
