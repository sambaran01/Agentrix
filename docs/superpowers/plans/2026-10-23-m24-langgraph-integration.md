# M2.4 LangGraph Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add optional, run-isolated LangGraph support that reuses Agentrix simulation, faults, recording, strict replay, and regression.

**Architecture:** `LangGraphAgent` adapts the existing `(input_data, ExecutionContext)` agent protocol to a compiled graph's public `ainvoke` API. LangChain-compatible wrappers use LangGraph's per-invocation injected `ToolRuntime` context and call only `context.tools`; no global context or parallel simulator is introduced. Reference graphs and CLI entry points exercise the existing pipeline.

**Tech Stack:** Python 3.12+, Pydantic v2, optional `langgraph` 1.x and `langchain-core` 1.x, pytest, Ruff, mypy, uv.

**Spec:** User request, Agentrix M2.4 Native LangGraph Integration.

## Global Constraints

- Core Agentrix must import and run without LangGraph installed.
- LangGraph and LangChain Core are optional dependencies, never core dependencies.
- Graph tool calls must pass through the existing per-run Agentrix context.
- Strict replay must not invoke simulation handlers; historical effects remain historical.
- No untrusted artifact code execution, unmanaged network interception, or external provider requirement.
- Preserve M1 and M2.1–M2.3 behavior; mark M2.4 complete only after verification.

## Review Focus

- Missing optional dependency must fail with an actionable error while core imports still work; test simulated absence and core-only environment.
- Parallel run contexts must not cross-contaminate tool calls or graph state; test concurrent isolated runs.
- ToolRuntime injection must preserve strict argument schemas and per-run boundary behavior; test tool node calls, invalid args, faults, and limits.
- Replay must use recorded outcomes without handlers; test replay and regression on a replayable graph capture.
- Safe graph's redacted idempotency key must remain unavailable to replay; test the existing fail-closed preflight.

---

### Task 1: Optional adapter and managed-tool wrappers

**Files:**
- Modify: `packages/python-sdk/pyproject.toml`, `uv.lock`
- Create: `packages/python-sdk/src/agentrix/integrations/__init__.py`
- Create: `packages/python-sdk/src/agentrix/integrations/langgraph.py`
- Modify: `packages/python-sdk/src/agentrix/simulation/tools.py` only if a public schema enumeration is needed
- Test: `tests/test_langgraph_integration.py`

**Interfaces:**
- `LangGraphAgent(name, graph, *, input_mapper=None, output_mapper=None, initial_state=None, config=None)` is an async callable accepted by `Agentrix.register_agent`.
- `make_agentrix_tools(tool_registry, names=None)` creates LangChain Core tools whose run-specific `ToolRuntime.context` must be an `ExecutionContext`.
- `LangGraphDependencyError` explains optional installation requirements.

- [x] Write tests for adapter construction, graph invocation/mapping, optional dependency absence, and wrapper schema/context validation.
- [x] Run targeted tests and confirm missing implementation fails.
- [x] Add bounded optional dependency ranges and resolve the lockfile.
- [x] Implement lazy dependency checks, isolated input/config copies, context injection, output validation, and tool wrappers.
- [x] Run targeted integration tests plus existing runner tests.

### Task 2: Stateful refund graph examples and end-to-end compatibility

**Files:**
- Create: `packages/python-sdk/src/agentrix/examples/langgraph_refund.py`
- Modify: `packages/python-sdk/pyproject.toml`
- Create: `scenarios/examples/refund-langgraph-unsafe.yaml`
- Create: `scenarios/examples/refund-langgraph-safe.yaml`
- Test: `tests/test_langgraph_cli.py`, `tests/test_langgraph_integration.py`, `tests/test_langgraph_optional.py`

**Interfaces:**
- Plugins register `langgraph-unsafe-refund` and `langgraph-safe-refund` using the existing installed-agent entry-point protocol.
- Graph state transitions are local and deterministic; node tool calls use `ExecutionContext.tools` or the explicit LangChain tool wrapper.

- [x] Add tests for multi-node conditional state flow, fault/retry effect counts, isolated concurrent runs, exception/cancellation, and recording completeness.
- [x] Run targeted tests and confirm they fail before implementation.
- [x] Implement the safe and unsafe compiled reference graphs and scenario fixtures.
- [x] Verify replay does not call registered handlers, regression matches unchanged replayable capture, output drift is detected, and safe redacted capture stays unavailable.
- [x] Run targeted tests and existing replay/regression/CLI tests.

### Task 3: Contracts, docs, and acceptance verification

**Files:**
- Modify: `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`
- Modify: `docs/API_DESIGN.md`, `docs/EXECUTION_MODEL.md`, `docs/REPLAY_DESIGN.md`, `docs/SECURITY.md`, `docs/TESTING_STRATEGY.md`, `docs/DECISIONS.md`

- [x] Document installation, plugin names, adapter mappings, ToolRuntime wrapper, checkpoint restrictions, trust boundaries, and safe/unsafe examples.
- [x] Record ADR for optional LangGraph integration and correct M2.4 roadmap status only after exit criteria pass.
- [x] Run locked sync, Ruff, format check, mypy, full pytest, CLI help, and `git diff --check`.
- [x] Verify core-only imports/execution without LangGraph and the optional integration with the locked dependencies.
