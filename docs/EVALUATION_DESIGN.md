# Evaluation and regression

## M1 deterministic assertions
M1/M2 scenario evaluation remains in Python and does not depend on the Rust coordinator.

- `max_tool_effects(tool, max)` counts matching committed `EffectRecord`s only. Its result contains actual count, maximum, pass/fail, and the effect IDs plus commit-event IDs that support the count.
- `final_state(path, equals)` resolves nested JSON object keys against the final state snapshot. Missing paths fail explicitly and remain distinct from JSON `null`.
- JSON equality is recursive and type-strict: booleans, integers, floats, strings, arrays, objects, and null are not coerced. In particular, `true` differs from `1`, and `1` differs from `1.0`.

Each typed result contains assertion type, expected and observed values, an `observed_present` flag, pass/fail, a diagnostic, and applicable evidence IDs. Final-state assertions use the immutable final-state snapshot as evidence; no state-path event IDs are claimed because M1 simulation events do not encode state paths.

Assertions are evaluated against available state/effect/event evidence even when invocation fails or times out. Those assertion outcomes are diagnostic only: agent or infrastructure errors remain `ERROR`, and run deadlines remain `TIMED_OUT`. Only a valid completed invocation with all assertions passing yields `PASSED`; completed invocation with any failed assertion yields `FAILED`.

Before final snapshots, the runner seals the simulation session. Unfinished registered tool calls are recorded and cancelled; any late handler result is rejected from committing. If an agent otherwise returns successfully with such unfinished calls, the run is `ERROR` (`unfinished_tool_calls`). Cancellation-suppressing handler code may continue running, but cannot mutate the closed simulation ledger; arbitrary agent code remains unsandboxed.

## Versioned reports
Every run attempts to write report schema version `1` to `.agentrix/runs/<run-id>/report.json`. Reports include scenario and agent identity, final and invocation outcomes, UTC timestamps and duration, validated output, final state, ordered events, committed effects, assertions, execution limits, and structured errors. The SDK result exposes `report_path` only after an atomic write succeeds.

The writer serializes a bounded 2 MiB artifact to a temporary file in the run directory, flushes it, then atomically replaces `report.json`. Run IDs must be canonical UUIDs. Writers and readers redact sensitive field names in output, state, assertion values, event/effect metadata, and idempotency keys; readers also reject lifecycle states the runner cannot produce. In-memory SDK results remain unredacted. Reports contain no raw exception tracebacks.

Redaction is field-name based, not secret-value detection. Secrets under ordinary field names or embedded in free-text values may remain. Reports are unsigned local files and should not be treated as tamper-proof evidence.

If persistence fails after an otherwise `PASSED` or `FAILED` run, the returned status becomes `ERROR`, `report_path` is absent, and `report_error` identifies the failure; the report cannot describe its own failed write. If an execution error or timeout already exists, that primary status/error is retained and the separate `report_error` is exposed. No report command or execution CLI is part of M1.6.

## M2.3 regression and drift detection
`Agentrix.regress(recording_id)` strictly replays one source recording and
compares managed interactions and agent output. It reuses the M2.2 replay cursor
for order, tool, canonical-argument, and outcome matching; no looser comparison
path exists. The default required categories are managed interactions and
agent output. Managed interactions are always required. Callers can set
`required_categories` to replace the optional default required set; unavailable
required evidence never becomes a match.

Each category (`managed_interactions`, `agent_output`, `assertions`,
`final_state`) reports `MATCH`, `DIFFERENT`, `UNAVAILABLE`, or `NOT_REQUESTED`.
Current replay can provide exact interaction evidence and its validated output.
Agent-output source provenance is a matching schema-v1 run report linked by
`source_run_id`; recordings do not assume an output snapshot exists. Output
comparison uses bounded `agentrix-json-v1` values, strict type distinctions,
and value-free JSON Pointer differences. Missing/redacted output is unavailable.

Assertion results in source reports are historical only. Replay creates no new
effect ledger, does not reevaluate assertions, and cannot reconstruct final
state. Those categories therefore remain unavailable; requiring either makes
the top-level result unavailable. Source assertion definitions/outcomes are not
compared as current behavior. No final-state comparison is inferred from tool
responses or source snapshots.

Status precedence is `ERROR` (replay execution/engine failure), `DIVERGED`
(strict interaction mismatch), `UNAVAILABLE` (required category unavailable),
`REGRESSION` (any compared category differs), then `MATCH`. Differences in
optional categories still produce `REGRESSION`; optional unavailable categories
are surfaced without blocking a match. A `MATCH` is limited to available
required evidence, not proof of scenario assertion or state equivalence. The
CLI `agentrix regress` uses exit codes 0 for match, 1 for regression/divergence,
and 2 for unavailable/invalid/error outcomes. Inputs and comparison work are
bounded; results identify source report/recording and replay provenance without
including compared values.

This is a single-recording comparison, not a multi-scenario suite or CI baseline
manager. Run reports/recordings are local unsigned artifacts, and field-name
redaction does not detect every secret.
This version evaluates interaction and output categories whenever possible and
reports assertion/state categories as unavailable; `NOT_REQUESTED` is reserved
for a future policy that explicitly skips a category.

## Probabilistic evaluation (later)
Optional LLM-as-judge scores are advisory and require evaluator model/prompt/version, rubric, sample count, uncertainty, and cost. Never use a judge as the sole arbiter of duplicate financial effects or policy enforcement.

## Retrieval metrics (later)
Recall@k, MRR, evidence relevance, and grounded-answer scoring only when labeled references exist; separate heuristic proxies from ground truth.

## M2.5 RAG checks
Schema-v1 `final_output` compares a nested structured agent-output path using
the existing strict JSON equality rules. `citations_supported` checks that each
string citation ID appears in document IDs actually observed from the managed
retrieval boundary. It can optionally require at least one citation. Missing,
malformed, or unobserved citations fail with value-conscious diagnostics.

Citation validity is evidence of reference membership only. It does not prove
that a document supports the answer, that policy interpretation is correct, or
that generated text is semantically safe. No LLM-as-judge is required. An
insufficient-evidence answer can be asserted explicitly and should contain no
unsupported citations. Provider/retriever failures remain execution errors
unless the agent deliberately handles the typed failure; an injected empty
response/result is an observed value and is not a fabricated provider success.

## Acceptance tests
A duplicate committed refund fails even if the agent says "success"; a repeated attempt with one idempotent commit passes; timeout-after-commit counts its actual effect; timeout-before-execution counts zero; missing final-state path fails; null/missing and scalar types remain distinct; reports round-trip as versioned JSON and are atomically persisted with sensitive values redacted.
