# Testing strategy

## Test pyramid
**Unit (M1):** schema validity, invalid YAML, path resolution, fault matching, effect counting, report serialization.
**Integration (M1):** callable agent through simulator to assertions and atomic JSON report; clean-install smoke test.
**Replay (M2):** captured calls only; no network fallback; missing/mismatched recording; adapter coverage gaps.
**Recovery (M3):** crash at every state/effect boundary, stale leases, duplicate delivery, coordinator restart.
**Security (M4):** unauthorized tool blocked, approval persisted/expired/rejected, input injection and redaction.
**End-to-end (M5):** UI backed by actual run records, safe local bind, trace-to-assertion navigation.
**Performance (M6):** reproducible concurrency, fault rate, latency, resource usage, effect safety.

## Mandatory M1 cases
1. Invalid schema version and unknown keys rejected.
2. Duplicate YAML keys and unsafe tags rejected.
3. Fresh initial state for each run.
4. Timeout before execution produces zero commits.
5. Timeout after commit records one commit and returns timeout.
6. Unsafe retry produces two commits and fails max-effect assertion.
7. Idempotent retry produces one commit and passes.
8. Missing state path fails.
9. CLI nonzero exit for failing scenario.
10. Atomic JSON report with version and event evidence.
11. Offline CLI unsafe refund exits `1` with two actual committed effects and a failed maximum-effect assertion.
12. Offline CLI safe refund exits `0` with one actual committed effect and passing assertions.
13. Report retrieval validates schema version, bounds file size, and rejects unsafe run IDs without executing code.

## CI gates (M1)
`uv sync --locked --all-packages`, `ruff check`, `ruff format --check`, `mypy`, `pytest`, CLI help and scenario validation, and both offline refund demos (including the expected failure exit code). Use exact repo configuration. No claims of green checks before running.

## M3 Rust gates
When Rust implementation begins, run `cargo fmt`, `cargo clippy`, and `cargo test` for Rust changes. Add Rust CI jobs only with M3; current M1/M2 CI remains Python-only. Integration tests must cover coordinator/worker HTTP/JSON compatibility, PostgreSQL transaction boundaries, crashes, retries, lease expiry, stale-worker fencing, graceful shutdown, and recovery. M6 tests additionally cover duplicate Redis Streams delivery against PostgreSQL truth.

## Test design rules
Use deterministic reference agents and simulators, fixed seeds, bounded waits, and isolated temporary directories. Do not require paid LLM APIs or network for core CI. Separate measured benchmarks from synthetic expected outputs.

## Acceptance reporting
Each task completion states test names, commands, observed results, unrun checks, environment, and remaining risks. Failing tests are not “known acceptable” without explicit approval.
