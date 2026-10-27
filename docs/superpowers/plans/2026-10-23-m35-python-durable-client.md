# M3.5 Python Durable Client Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an optional typed Python HTTP client and distinct CLI for submitting and inspecting workflows executed by the Rust/PostgreSQL coordinator.

**Architecture:** Keep Python local simulation independent. The new `agentrix.durable` package validates Rust `/v1` JSON contracts and calls only documented routes. Add one read-only Rust results route because current metadata endpoints intentionally omit step outputs. The binary's built-in `json.identity` handler supplies the real cross-language execution path; Rust remains authoritative for all durable state.

**Tech Stack:** Python 3.12+, Pydantic v2, optional HTTPX, Typer, Rust stable, Axum, SQLx/PostgreSQL, pytest and existing Cargo tests.

**Spec:** User-provided M3.5 scope; protocol is documented in `docs/API_DESIGN.md`.

## Global Constraints

- Do not serialize Python callables or scenario YAML into durable workflows.
- Do not retry mutations automatically; ambiguous `POST` outcomes remain unknown.
- Preserve existing `/v1` contracts, coordinator loopback binding, and M1–M3.4 behavior.
- Unknown response fields may be ignored; unknown enum values must fail validation.
- Run real Python → Rust → PostgreSQL acceptance with a disposable test database before marking M3.5 complete.
- Do not commit or push unless explicitly authorized.

## Review Focus

- Creation timeout after the coordinator commits: raise an ambiguity error and never retry the POST.
- JSON `null` versus absent step output: result contract carries an explicit output-presence bit.
- Unknown coordinator enum values: strict model parsing must fail rather than coerce.
- Retry/effect fields may contain sensitive evidence: do not include raw payloads in exceptions or logs.
- Polling can outlive the requested deadline: use a monotonic total deadline and preserve caller cancellation.

---

### Task 1: Cross-language response model and optional client

**Files:**
- Create: `packages/python-sdk/src/agentrix/durable/models.py`
- Create: `packages/python-sdk/src/agentrix/durable/errors.py`
- Create: `packages/python-sdk/src/agentrix/durable/client.py`
- Create: `packages/python-sdk/src/agentrix/durable/__init__.py`
- Modify: `packages/python-sdk/pyproject.toml`
- Test: `tests/test_durable_client.py`

**Interfaces:**
- `AsyncDurableClient.create_workflow(name, steps, input={}) -> DurableWorkflow`
- `get_workflow`, `list_steps`, `list_results`, `list_events`, `list_attempts`, `get_external_operation`, `cancel_workflow`, and `resolve_external_operation` return frozen Pydantic wire models.
- `wait_for_workflow(..., timeout, poll_interval) -> DurableWorkflow` returns terminal or attention-required state and raises `WorkflowWaitTimeoutError` on a client-side deadline.
- HTTP timeout during create raises `AmbiguousWorkflowSubmissionError`.

- [ ] Add contract/model tests for enums, UUIDs, datetimes, unknown additive fields, unknown enum values, strict JSON request values, pagination limits, and tagged absent/null result output.
- [ ] Add mock-transport client tests for successful resources, structured API errors, malformed responses, coordinator unavailability, timeout behavior, no mutation retries, cancellation, and wait deadlines.
- [ ] Implement the optional `durable` extra with `httpx`; keep `agentrix` and `agentrix.durable.models` usable without HTTPX and make client import failure actionable.
- [ ] Run targeted Python tests, Ruff, and mypy.

### Task 2: Persisted outputs API

**Files:**
- Modify: `crates/agentrix-coordinator/src/app.rs`
- Modify: `crates/agentrix-coordinator/src/persistence/repository.rs` only if existing step reads do not suffice
- Test: `crates/agentrix-coordinator/tests/http_contract.rs`

**Interfaces:**
- Add `GET /v1/workflows/{id}/results`; return ordered step IDs/statuses and output values without inputs.
- Include an explicit `has_output` flag so a persisted JSON `null` differs from no output.

- [ ] Add route contract tests for order, `null` versus absent, not found, bounded result count, and sanitized failures.
- [ ] Implement the read-only route by reusing the existing repository's ordered step query.
- [ ] Run Rust formatting, Clippy, and focused HTTP/PostgreSQL tests.

### Task 3: CLI durable command group

**Files:**
- Create: `packages/python-sdk/src/agentrix/durable/cli.py`
- Modify: `packages/python-sdk/src/agentrix/cli.py`
- Test: `tests/test_durable_cli.py`

**Interfaces:**
- `agentrix durable submit/status/steps/results/events/attempts/effect/cancel/resolve` map one-to-one to implemented SDK/API operations.
- Submit reads JSON, not scenario YAML; coordinator URL is explicit/configurable; `--json` is supported for output.

- [ ] Test help, parsing, remote errors, human/JSON output, URL option, and exit statuses using a mocked client.
- [ ] Implement commands without importing HTTPX on local command paths or starting services.
- [ ] Run targeted CLI tests and existing CLI regressions.

### Task 4: Real Python → Rust → PostgreSQL acceptance

**Files:**
- Test: `tests/test_durable_e2e.py`
- Modify: `.github/workflows/ci.yml`
- Modify: `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/TESTING_STRATEGY.md`, `docs/TECH_STACK.md`, `docs/DECISIONS.md`

**Interfaces:**
- E2E starts the actual Rust coordinator against an explicitly configured disposable PostgreSQL database and uses the installed Python client against it.
- Verify a three-step `json.identity` workflow, persisted outputs/events/attempts, restart visibility, cancellation, unknown handler rejection, and a durable attention state from an explicit deterministic test fixture if supported by the existing Rust handler contracts.

- [ ] Add environment-gated E2E tests that skip locally when no dedicated test database is configured but fail when CI explicitly enables acceptance mode.
- [ ] Run against an isolated real PostgreSQL database; do not rely only on mock HTTP responses.
- [ ] Update Python/Rust CI integration to install the optional extra, build the coordinator, and run the real path against a PostgreSQL service.
- [ ] Run locked Cargo checks, Python checks, wheel/core-only dependency checks, E2E workflows, and `git diff --check`.
- [ ] Mark M3.5 complete only if the real acceptance path passes; otherwise leave it incomplete and report the blocker.
