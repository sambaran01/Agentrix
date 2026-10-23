# M1 implementation plan — coding-session-sized tasks

**Current status:** M1.1–M1.7 complete against local acceptance checks (2026-10-23); hosted CI run pending. `uv sync` and `uv run` could not run because `uv` is unavailable; verification used the existing Python 3.12 virtual environment. Follow `AGENTS.md` and keep M2 not started.

## M1.1 — Repository foundation
**Objective:** installable Python package and working CLI help.
**Files:** `pyproject.toml`, `uv.lock`, `packages/python-sdk/pyproject.toml`, `packages/python-sdk/src/agentrix/__init__.py`, `packages/python-sdk/src/agentrix/cli.py`, `tests/`, `.gitignore`, `.github/workflows/ci.yml`, README updates.
**Work:** uv workspace; Python >=3.12; Typer CLI; pytest/Ruff/mypy config; minimal import/CLI smoke tests; ignore `.agentrix/runs/`, `.venv/`, caches.
**Acceptance:** clean `uv sync --all-packages`; `uv run agentrix --help`; import works; lint, format, type, tests pass in CI. **Out:** scenario parser, simulation, Rust durable backend, database.

## M1.2 — Scenario contracts
**Status:** COMPLETE; local acceptance checks pass (2026-10-23).
**Objective:** strict versioned YAML parsing.
**Files:** `packages/python-sdk/src/agentrix/scenarios/models.py`, `packages/python-sdk/src/agentrix/scenarios/loader.py`, `packages/python-sdk/src/agentrix/cli.py`, `scenarios/examples/refund-timeout.yaml`, and scenario tests.
**Work:** Pydantic discriminated unions, safe YAML duplicate-key rejection, bounds, JSON-compatible values, informative errors.
**Acceptance:** valid refund YAML accepted; unsupported version/unknown keys/unsafe tag/duplicate key rejected; `agentrix validate` exit codes verified. **Out:** executing agents.
**Evidence:** `uv sync --all-packages`, CLI help and valid fixture, Ruff check/format, mypy, and pytest (36 passed) all pass. Invalid CLI input exits with code 1.

## M1.3 — Callable adapter and runner skeleton
**Status:** COMPLETE; local acceptance checks pass (2026-10-23).
**Objective:** execute registered sync/async Python agents with explicit tool handles.
**Files:** `adapters/`, `runner/`, tests.
**Work:** typed callable protocol and immutable context, unique-name registry, JSON-object output validation, run IDs, structured errors, cooperative async cancellation, and honest elapsed-time reporting for sync functions that cannot be stopped safely. Successful invocation is an intermediate outcome, not a passed scenario. No generic monkey-patching.
**Acceptance:** sync/async agents execute; missing agent and invalid signatures fail clearly; agent exception yields ERROR; invalid output is rejected; async cancellation and sync timeout limitations are tested. **Out:** simulation, fault injection, assertion evaluation, reports, execution CLI, LangGraph, recording.
**Evidence:** `uv sync --all-packages`, `uv run agentrix --help`, valid scenario CLI check, Ruff check/format, mypy (12 source files), and pytest (59 passed) pass. Invalid CLI input exits with code 1.

## M1.4 — Stateful tool simulator
**Status:** COMPLETE; local acceptance checks pass (2026-10-23).
**Objective:** isolated simulated tools and committed-effect ledger.
**Files:** `simulation/state.py`, `simulation/context.py`, `simulation/tools.py`, `simulation/effects.py`, `simulation/events.py`, `simulation/reference_tools.py`, runner/context integration, tests.
**Work:** fresh deep-copied state per run, strict Python tool registration, sync/async calls, invocation/attempt/effect/response event records, atomic state/effect commits, idempotent and non-idempotent refund tools.
**Acceptance:** state isolation; read-only lookup has no effects; one successful refund records one effect; repeated non-idempotent refunds record two; same idempotency key returns the prior result without a second effect; async concurrent calls serialize. **Out:** fault execution, assertion evaluation, persistent reports, live service interception.
**Evidence:** `.venv` CLI help and valid scenario checks; Ruff check/format; mypy (20 source files); pytest (81 passed); invalid CLI input exits with code 1. `uv sync --all-packages` could not run because `uv` is unavailable in the shell; verification used the existing project virtual environment.

## M1.5 — Fault injection
**Status:** COMPLETE; local acceptance checks pass (2026-10-23).
**Objective:** deterministic per-run faults and registered-tool invocation budgets.
**Files:** `simulation/faults.py`, `simulation/tools.py`, runner integration, typed errors, tests, and contract documentation.
**Work:** 1-based per-tool attempt matching, timeout-before, timeout-after-commit, simulated service errors, deterministic async assignment, and invocation-based `max_tool_calls` enforcement.
**Acceptance:** actual after-commit effect persists and precedes timeout event; before-execution and service faults commit nothing; read-only timeout invents no effect; retries and idempotency are counted correctly; over-budget calls stop at the tool boundary. **Out:** worker crash/restart, assertion evaluation, reports.
**Evidence:** existing virtualenv CLI help and valid/invalid scenario checks; Ruff check/format, mypy (21 source files), and pytest (95 passed). `uv sync --all-packages` is unverified because `uv` is unavailable in the shell.

## M1.6 — Assertions and reports
**Status:** COMPLETE; local acceptance checks pass (2026-10-23).
**Objective:** trustworthy evidence and stable local artifacts.
**Files:** `evaluation/`, `reports/`, tests.
**Work:** max committed effect records with effect/commit-event evidence; nested final-state assertions with strict JSON type comparison and missing/null distinction; final scenario status plus invocation outcome; report schema v1 with UTC timestamps, state/effects/events/assertions/limits/errors; name-based sensitive-value redaction; 2 MiB size bound and atomic write under `.agentrix/runs/<run-id>/report.json`.
**Acceptance:** duplicate non-idempotent refund fails; idempotent replay passes; injected before/after-commit semantics use actual effect evidence; missing state path and strict-value mismatches fail; error/timeout cannot become PASSED; JSON report is versioned, serializable, redacted, bounded, and atomically persisted; write failure cannot silently retain a passing status. **Out:** execution/report CLI, replay, demo.
**Evidence:** `.venv` CLI help and valid scenario check; Ruff check/format; mypy (29 source files); pytest (109 passed), including report failure and size-bound tests. `uv sync --all-packages` and `uv run` commands are unverified because `uv` is unavailable in the shell.

## M1.7 — End-to-end CLI and demo
**Status:** COMPLETE locally; hosted CI pending.
**Objective:** useful standalone agent testing tool.
**Files:** `cli.py`, installed-agent entry points, `examples/refund_agents.py`, `scenarios/examples/`, integration tests, README, DEMO, and Python CI.
**Work:** `agentrix test <scenario.yaml>`, `agentrix report <run-id>`, redacted JSON output option, deterministic unsafe/safe refund demos, documented extension mechanism, stable exit codes, and clean-checkout instructions.
**Acceptance:** unsafe retry records two committed effects and exits `1`; safe idempotent retry records one effect and exits `0`; reports retrieve and validate; invalid and unknown inputs exit `2`; CI runs Python checks, CLI smoke tests, and both offline demos. Local `pytest` passes 119 tests including command-level demo/report checks; Ruff lint/format and mypy pass. The existing CLI executable passes help and scenario validation. `uv sync`/`uv run` and direct installed-entry-point demo commands are unverified because `uv` is unavailable and the existing environment predates the new entry-point metadata. Hosted CI is pending.

## M1 completion gate
Do not mark M1 complete until all seven tasks and the mandatory cases in `docs/TESTING_STRATEGY.md` pass. Verify a clean locked install when `uv` is available; if it is unavailable, run the existing project environment and document the install verification limitation separately from local test results.

## Next Codex instruction
M1 is complete locally. M2 remains not started; begin it only when explicitly authorized, after reviewing its recording/replay specifications.
