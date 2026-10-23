# Agentrix

**Build agents. Break them. Trust them.**

Agentrix is a local-first, open-source-oriented developer platform for **testing, simulating, debugging, and eventually durably executing AI agents**. Connect an existing Python agent, run versioned scenarios against stateful simulated tools, inject failures, assert correctness, and inspect structured evidence. Python owns agent execution and testing; a Rust durable coordinator and backend infrastructure begin in M3. Later milestones add recorded replay, regression comparisons, permissioned tools and approvals, a local observability UI, and distributed workers.

> **Status: M1.1–M1.3 implemented locally.** The installable Python package, CLI help, strict scenario validation, `agentrix validate`, and direct SDK invocation of registered sync/async Python agents are available. Simulation, faults, assertions, reports, and CLI execution remain planned.

## Who it serves

AI engineers, applied ML engineers, backend developers, and infrastructure teams building agents that use LLMs, tools, RAG, APIs, and long-running workflows.

## Why it exists

A demo agent may succeed under ideal conditions but duplicate a payment after a timeout, act on bad retrieval results, lose progress on restart, or regress after a prompt change. Agentrix makes those cases testable with **explicit tool-effect semantics**, deterministic simulated state, and inspectable run artifacts.

## Planned workflow

1. Install the `agentrix` Python package (M1).
2. Register a synchronous or asynchronous Python callable as an agent (M1.3).
3. Write and validate a versioned YAML scenario with initial state, faults, and assertions using `agentrix validate <scenario.yaml>` (M1).
4. Invoke a registered agent against a validated scenario through the Python SDK (M1.3). Invocation success is not assertion success.
5. Run `agentrix test scenarios/` and inspect JSON reports when the M1 simulation, assertion, and report tasks are implemented.
6. Record and replay supported model/tool interactions, without hidden live calls (M2).
7. Execute durable workflows and inspect them in a local UI (M3–M5).

M1.3 invokes the registered agent and returns a typed intermediate outcome. Scenario simulation, fault injection, assertion evaluation, persistent reports, and an execution CLI remain later M1 tasks.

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

```powershell
uv sync --all-packages
uv run agentrix --help
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
```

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
