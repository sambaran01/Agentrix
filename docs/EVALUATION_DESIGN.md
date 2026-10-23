# Evaluation and regression

## M1 deterministic assertions
M1/M2 scenario evaluation remains in Python and does not depend on the Rust coordinator.

- `max_tool_effects(tool, max)`: count committed effect records, not requests.
- `final_state(path, equals)`: resolve path of JSON object keys; missing path fails.
Return per-assertion `{type, passed, expected, observed, evidence_event_ids, message}`. A run passes only if execution completes within limits and all assertions pass.

## Result model
Include run ID, scenario ID/version, agent reference/version when known, status, timestamps, events, final simulated state (redacted), assertion outcomes, and error category. Persist report atomically. Preserve raw evidence identifiers for debugging.

## M2 regression
Compare scenario suite across agent/model/prompt revisions; align by scenario ID and report newly failing assertions, fixed assertions, and changed event sequences. Baseline must be explicit and versioned.

## Probabilistic evaluation (later)
Optional LLM-as-judge scores are advisory and require evaluator model/prompt/version, rubric, sample count, uncertainty, and cost. Never use a judge as the sole arbiter of duplicate financial effects or policy enforcement.

## Retrieval metrics (later)
Recall@k, MRR, evidence relevance, and grounded-answer scoring only when labeled references exist; separate heuristic proxies from ground truth.

## Acceptance tests
A duplicate committed refund fails even if agent says "success"; a repeated attempt with one idempotent commit passes; missing final-state path fails; invalid evaluator config is rejected.
