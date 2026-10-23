# Demo plan — evidence, not theater

**Status:** All demos are planned. Do not present examples or expected output as measured results.

## M1: refund timeout after commit
**Setup:** Install Python SDK, register reference refund agent and simulator tools; run `scenarios/examples/refund-timeout.yaml`.
**State:** order `123` paid, not refunded; simulator records committed refund effects separately from invocation attempts.
**Fault:** first `refund_order` call commits then returns a timeout.
**Checks:** a correctly idempotent agent may recover and report one committed effect; an unsafe retry produces two commits and **must fail** `max_tool_effects: 1`. Ensure the simulator can model duplicate commits, not merely repeated attempts.
**Evidence:** CLI status, JSON run ID, ordered tool events, before/after state, assertion details.
**M1 pass:** happy path succeeds; unsafe retry fails; invalid schema is rejected; outputs reproducible for deterministic reference agents.

## M2: replay a captured failure
Capture supported model/tool outputs, disconnect live providers, replay; assert no live calls, event alignment, and explicit failure on missing capture. Compare two agent versions; report changed decisions.

## M3: recovery
Run a multi-step workflow through the Rust/Tokio coordinator and Axum API, persist through SQLx/PostgreSQL, and execute steps in Python workers over versioned HTTP/JSON. Terminate worker and coordinator at defined points; restart and verify legal transitions, checkpoint restoration, and no unintended duplicate committed effects for supported idempotent actions. Show ambiguous outcome handling for unsupported writes.

## M4: approval enforcement
Attempt a sensitive refund without approval: blocked. Approve and resume: allowed. Reject or expire: no effect. Restart while waiting: request persists.

## M5: developer studio
Open local UI; select an actual run; navigate workflow DAG, event timeline, fault injection, effect records, replay differences, and evaluation. No mock dashboards.

## M6: 1,000-workflow benchmark
Publish environment, versions, concurrency, seeds, fault schedule, provider mocks, run commands, raw logs, and a reproducible summary. Report completion %, recovery time, p95/p99 latency, throughput, RAM/CPU, retry attempts, and committed-effect duplicates. State which operations are idempotent and how duplicates were detected.

## Demo integrity
Record observed results and known failures. Do not invent screenshots, performance numbers, green checks, or externally guaranteed exactly-once behavior.
