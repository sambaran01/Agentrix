# Agentrix

**Build agents. Break them. Trust them.**

Agentrix is a local-first, open-source-oriented developer platform for **testing, simulating, debugging, and eventually durably executing AI agents**. Connect an existing Python agent, run versioned scenarios against stateful simulated tools, inject failures, assert correctness, and inspect structured evidence. Python owns agent execution and testing; a Rust durable coordinator and backend infrastructure begin in M3. Later milestones add recorded replay, regression comparisons, permissioned tools and approvals, a local observability UI, and distributed workers.

> **Status: M1 complete locally; hosted CI pending.** Agentrix provides strict scenario validation, sync/async agent invocation, isolated tool simulation, deterministic faults and assertions, redacted JSON reports, and end-to-end `test`/`report` commands with offline refund examples.

## Who it serves

AI engineers, applied ML engineers, backend developers, and infrastructure teams building agents that use LLMs, tools, RAG, APIs, and long-running workflows.

## Why it exists

A demo agent may succeed under ideal conditions but duplicate a payment after a timeout, act on bad retrieval results, lose progress on restart, or regress after a prompt change. Agentrix makes those cases testable with **explicit tool-effect semantics**, deterministic simulated state, and inspectable run artifacts.

## Planned workflow

1. Install the `agentrix` Python package (M1).
2. Register a synchronous or asynchronous Python callable as an agent (M1.3).
3. Write and validate a versioned YAML scenario with initial state, faults, and assertions using `agentrix validate <scenario.yaml>` (M1).
4. Run a scenario with `agentrix test <scenario.yaml>` (M1.7); execution uses explicitly registered installed-agent plugins and simulated tools.
5. Inspect assertion evidence, effects, and errors with `agentrix report <run-id>` or `agentrix report <run-id> --json`. SDK users can also call `await app.run(scenario)`; reports are stored under `.agentrix/runs/<run-id>/report.json`.
6. Record and replay supported model/tool interactions, without hidden live calls (M2).
7. Execute durable workflows and inspect them in a local UI (M3–M5).

M1.6 returns a final scenario status and typed invocation outcome, evaluates assertions only against actual run evidence, and persists a redacted, bounded report atomically. M1.7 completes the offline scenario CLI and reproducible refund demonstrations.

## Milestones

| Milestone | Goal | Status |
|---|---|---|
| M1 | Python SDK, scenario validation, stateful simulation, faults, assertions, CLI | In progress |
| M2 | Recording, strict replay, regression, LangGraph adapter | Not started |
| M3 | Rust durable execution engine, Axum APIs, PostgreSQL recovery | Not started |
| M4 | Tool permissions, approvals, audit and isolation | Not started |
| M5 | OpenTelemetry and React dashboard | Not started |
| M6 | Redis Streams, distributed workers, scale benchmarks | Not started |

See [ROADMAP.md](ROADMAP.md) and [M1 implementation plan](docs/M1_IMPLEMENTATION_PLAN.md).

## Architecture

M1–M2 remain Python-first for the SDK, agent integrations, scenario validation, local testing, simulation, evaluation, recording, and replay. M3 introduces a Rust control plane (Tokio and Axum) that persists durable workflow state in PostgreSQL and communicates with Python agent workers over versioned HTTP/JSON. Redis Streams is added only in M6 as non-authoritative coordination. LangGraph/LangChain remain optional Python adapters, not foundational dependencies.

See [ARCHITECTURE.md](ARCHITECTURE.md), [product specification](docs/PRODUCT_SPEC.md), and [technology stack](docs/TECH_STACK.md).

## Development setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

**Windows PowerShell:**
```powershell
uv sync --locked --all-packages
uv run agentrix --help
uv run agentrix validate scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml
$unsafeOutput = uv run agentrix test scenarios/examples/refund-unsafe.yaml 2>&1
$unsafeStatus = $LASTEXITCODE
if ($unsafeStatus -ne 1) { throw "Expected unsafe scenario to exit 1; got $unsafeStatus" }
$unsafeOutput
$unsafeRunId = ($unsafeOutput | Select-String '^Run ID: ([0-9a-f-]{36})$').Matches[0].Groups[1].Value
uv run agentrix report $unsafeRunId
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
```

**Linux/macOS:**
```sh
uv sync --locked --all-packages
uv run agentrix --help
uv run agentrix validate scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml
unsafe_status=0
unsafe_output=$(uv run agentrix test scenarios/examples/refund-unsafe.yaml 2>&1) || unsafe_status=$?
test "$unsafe_status" -eq 1
printf '%s\n' "$unsafe_output"
unsafe_run_id=$(printf '%s\n' "$unsafe_output" | sed -n 's/^Run ID: //p' | head -n 1)
uv run agentrix report "$unsafe_run_id"
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
```

The safe demo passes with one committed effect. The unsafe demo retries without an idempotency key and fails its `max_tool_effects: 1` assertion after two commits.

### Agent plugins

The CLI resolves `scenario.agent` against installed Python entry points in the `agentrix.agents` group. Each selected entry point must load a synchronous registration function that calls `app.register_agent(...)` and explicitly registers any simulated tools it needs. Installed Python code is trusted code: this mechanism is not a sandbox. Do not run scenarios that select agent packages you do not trust.

## Safety and correctness boundaries

- A tool **invocation** is not the same as a committed **effect**.
- A timeout after commit can leave the caller uncertain; do not equate an error with no side effect.
- Replay of captured outputs is not the same as deterministic fresh LLM execution.
- No universal exactly-once external side-effect guarantee.
- Never execute untrusted code without an explicit isolation boundary.
- Do not store secrets or unredacted sensitive data in traces.

## Documentation index

[Agent instructions](AGENTS.md) · [Roadmap](ROADMAP.md) · [Architecture](ARCHITECTURE.md) · [Demo plan](DEMO.md) · [Contributing](CONTRIBUTING.md) · [All design docs](docs/PRODUCT_SPEC.md)

## License

**No license is included in this fresh documentation starter.** Select and add a license before public distribution. Do not assume that “open-source-oriented” grants redistribution rights.
