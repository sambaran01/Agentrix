# M1 implementation plan — coding-session-sized tasks

**Current status:** M1.1 implemented and locally verified; hosted CI run pending. M1.2 and M1.3 implemented and locally verified (2026-10-23). M1.4–M1.7 are NOT STARTED. Follow `AGENTS.md`. Implement one task per Codex session unless explicitly authorized.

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
**Objective:** isolated simulated tools and committed-effect ledger.
**Files:** `simulation/state.py`, `simulation/tools.py`, `simulation/effects.py`, tests.
**Work:** fresh state per run, handler registration, invocation/attempt/effect/response records, idempotent and non-idempotent refund mocks.
**Acceptance:** state isolation; one successful non-idempotent attempt = one effect; repeated attempts can produce two effects; idempotency key prevents second effect when modeled. **Out:** live service interception.

## M1.5 — Fault injection
**Objective:** deterministic before-execution and after-commit failures.
**Files:** `simulation/faults.py`, tests.
**Work:** 1-based occurrence matching, timeout-before, timeout-after-commit, error response, overlapping-rule validation.
**Acceptance:** after-commit effect persists despite timeout; before-execution commits nothing; repeated retries counted accurately. **Out:** worker crash/restart.

## M1.6 — Assertions and reports
**Objective:** trustworthy evidence and stable local artifacts.
**Files:** `evaluation/`, `reports/`, tests.
**Work:** max committed effects, final state, per-assertion evidence, versioned JSON, atomic write under `.agentrix/runs/<run-id>/`, redaction.
**Acceptance:** unsafe duplicate refund fails; missing state path fails; JSON round-trip; no secrets in fixtures/reports. **Out:** replay.

## M1.7 — End-to-end CLI and demo
**Objective:** useful standalone agent testing tool.
**Files:** `cli.py`, `examples/support-agent/`, `scenarios/examples/`, integration tests, README, DEMO.
**Work:** `agentrix test <file-or-dir>`, `agentrix report <run-id>`, JSON output option, deterministic refund demo, exit codes, clean checkout instructions.
**Acceptance:** happy path passes; timeout-after-commit unsafe retry fails; idempotent retry passes; CI green; demonstration reproducible offline.

## M1 completion gate
Do not mark M1 complete until all seven tasks and all ten mandatory cases in `docs/TESTING_STRATEGY.md` pass in a clean environment. Document actual command output and limitations.

## Next Codex instruction
When authorized to continue, implement **M1.4 only**. Read `AGENTS.md`, `ROADMAP.md`, this plan, and relevant domain specifications first. Do not start M1.5.
