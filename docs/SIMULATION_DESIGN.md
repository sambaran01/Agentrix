# Simulation and fault injection

## M1.4–M1.5 simulator contract
The simulator is a Python-local component, separate from the future Rust durable coordinator. `Agentrix.run()` deep-copies `scenario.simulation.initial_state` into a fresh in-memory session. Tool handlers are explicitly registered in Python with strict Pydantic argument models; scenario YAML never supplies executable handlers.

Agents call tools through `await context.tools.call(name, **arguments)` or, from a synchronous agent, `context.tools.call_sync(name, **arguments)`. A handler receives validated arguments and a per-attempt context containing a deep state snapshot. It returns a JSON object for read-only behavior or a `ToolOutcome` with effect proposals. Handlers do not mutate the session store directly.

The runner validates the response, effect metadata, and all state-update paths before applying changes. A commit replaces state and appends effect records with their matching `tool.effect_committed` events; validation or handler errors leave both state and ledger unchanged. This is in-memory atomicity within one session, not crash durability.

## Accounting and ordering
Each call records an invocation. A handler attempt starts only after tool lookup, argument validation, and idempotency-cache lookup; invalid arguments, unknown tools, and cache hits therefore have no attempt. Each configured fault applies to one 1-based per-tool attempt occurrence, and injected before-execution/service faults still count as attempts. Sequence numbers, not timestamps, define run-local event ordering.

`timeout_before_execution` records invocation and attempt, skips the handler, and emits `tool.error` with `injected_timeout`; it cannot commit an effect. `error_response` has the same ordering but emits `simulated_service_error`. `timeout_after_commit` runs the handler and commits only its actual successful outcome, including any effect events, before emitting `tool.error` with `injected_timeout`; it suppresses `tool.response`. A failing handler produces its ordinary error without a synthetic effect or an injected after-commit timeout. A successful read-only handler produces no effect before its timeout. Fault occurrence counters reset per run; async attempt assignment follows the serialized lock order.

Each committed effect records a unique `effect_id`, `run_id`, tool name, invocation and attempt IDs, optional idempotency key, structured metadata, and the sequence of its `tool.effect_committed` event. Invocations, attempts, read-only calls, and idempotent replays do not count as effects.

## Reference tools and idempotency
`register_reference_tools()` adds deterministic `lookup_order` and `refund_order` handlers. Lookup returns the order without an effect. Refund requires an existing paid order, sets `refunded`, increments `refund_count`, and records one effect. The default refund registration is non-idempotent: each accepted call can commit another effect even when `refunded` is already true.

With `idempotent_refunds=True`, a non-empty key is scoped by tool name and run. Reusing it with the same validated arguments returns the original output without another attempt or effect. Reusing it with different arguments fails with `idempotency_key_conflict`; different keys represent distinct requests. Keys and cached results do not cross runs.

## Concurrency and limits
Async tool calls in one run are serialized with an `asyncio.Lock` on the run's event loop. Synchronous calls run inline on the owning runner thread and are rejected while an async tool call is active. The session is not thread-safe and does not promise cross-thread access. A synchronous handler cannot be forcibly stopped when the scenario timeout expires. Cooperative cancellation of an async agent does not prove that arbitrary external effects stopped.

`max_tool_calls` counts boundary invocations, including successful, invalid, unknown, idempotent-replay, and faulted requests. A request beyond the limit records `tool.invoked` followed by `tool.error` with `tool_call_limit_exceeded`, and does not start an attempt. This bounds only calls through the registered tool interface. There is no network interception: agent code can still make unregistered external calls, which remain outside the limit. Registered handlers are Python code and must remain local and deterministic. M1.6 evaluates assertions against the actual final state and committed-effect ledger, then persists a bounded, redacted report atomically. Scenario status remains `ERROR` or `TIMED_OUT` if invocation did not complete successfully, regardless of matching assertions.

RAG tool simulation is M2+; do not add a vector database to the core simulator.
