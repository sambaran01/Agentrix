# Evaluation and regression

## M1 deterministic assertions
M1/M2 scenario evaluation remains in Python and does not depend on the Rust coordinator.

- `max_tool_effects(tool, max)` counts matching committed `EffectRecord`s only. Its result contains actual count, maximum, pass/fail, and the effect IDs plus commit-event IDs that support the count.
- `final_state(path, equals)` resolves nested JSON object keys against the final state snapshot. Missing paths fail explicitly and remain distinct from JSON `null`.
- JSON equality is recursive and type-strict: booleans, integers, floats, strings, arrays, objects, and null are not coerced. In particular, `true` differs from `1`, and `1` differs from `1.0`.

Each typed result contains assertion type, expected and observed values, an `observed_present` flag, pass/fail, a diagnostic, and applicable evidence IDs. Final-state assertions use the immutable final-state snapshot as evidence; no state-path event IDs are claimed because M1 simulation events do not encode state paths.

Assertions are evaluated against available state/effect/event evidence even when invocation fails or times out. Those assertion outcomes are diagnostic only: agent or infrastructure errors remain `ERROR`, and run deadlines remain `TIMED_OUT`. Only a valid completed invocation with all assertions passing yields `PASSED`; completed invocation with any failed assertion yields `FAILED`.

## Versioned reports
Every run attempts to write report schema version `1` to `.agentrix/runs/<run-id>/report.json`. Reports include scenario and agent identity, final and invocation outcomes, UTC timestamps and duration, validated output, final state, ordered events, committed effects, assertions, execution limits, and structured errors. The SDK result exposes `report_path` only after an atomic write succeeds.

The writer serializes a bounded 2 MiB artifact to a temporary file in the run directory, flushes it, then atomically replaces `report.json`. Run IDs must be canonical UUIDs. Sensitive values under names containing password, secret, token, credential, authorization, API/private/access key, card number, security code, or SSN markers are redacted in persisted output, state, assertion values, and event/effect metadata; idempotency keys are redacted as opaque identifiers. In-memory SDK results remain unredacted. Reports contain no raw exception tracebacks.

If persistence fails after an otherwise `PASSED` or `FAILED` run, the returned status becomes `ERROR`, `report_path` is absent, and `report_error` identifies the failure; the report cannot describe its own failed write. If an execution error or timeout already exists, that primary status/error is retained and the separate `report_error` is exposed. No report command or execution CLI is part of M1.6.

## M2 regression
Compare scenario suite across agent/model/prompt revisions; align by scenario ID and report newly failing assertions, fixed assertions, and changed event sequences. Baseline must be explicit and versioned.

## Probabilistic evaluation (later)
Optional LLM-as-judge scores are advisory and require evaluator model/prompt/version, rubric, sample count, uncertainty, and cost. Never use a judge as the sole arbiter of duplicate financial effects or policy enforcement.

## Retrieval metrics (later)
Recall@k, MRR, evidence relevance, and grounded-answer scoring only when labeled references exist; separate heuristic proxies from ground truth.

## Acceptance tests
A duplicate committed refund fails even if the agent says "success"; a repeated attempt with one idempotent commit passes; timeout-after-commit counts its actual effect; timeout-before-execution counts zero; missing final-state path fails; null/missing and scalar types remain distinct; reports round-trip as versioned JSON and are atomically persisted with sensitive values redacted.
