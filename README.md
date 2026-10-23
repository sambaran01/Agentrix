# Agentrix

**Build agents. Break them. Trust them.**

Agentrix is a local-first, open-source-oriented developer platform for **testing, simulating, debugging, and eventually durably executing AI agents**. Connect an existing Python agent, run versioned scenarios against stateful simulated tools, inject failures, assert correctness, and inspect structured evidence. Python owns agent execution and testing; a Rust durable coordinator and backend infrastructure begin in M3. M2 adds versioned recording, strict offline replay, and replay-based regression comparison; later milestones add permissioned tools and approvals, a local observability UI, and distributed workers.

> **Status: M1 and M2 complete locally; hosted CI pending.** Agentrix provides strict scenario validation, sync/async agent invocation, isolated tool simulation, deterministic faults and assertions, bounded local reports and recordings, strict managed-boundary replay, regression checks, optional LangGraph integration, and offline model/retrieval fixtures. Local verification is not a claim of production readiness or hosted CI success; see [M2 release readiness](docs/M2_RELEASE_READINESS.md).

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
6. Opt in to recording registered-tool interactions with `agentrix test <scenario.yaml> --record` or `await app.run(scenario, record=True)` (M2.1), then replay with `agentrix replay <recording-id>` (M2.2).
7. Compare strict replay interactions and output with `agentrix regress <recording-id>` (M2.3); assertion and final-state comparisons remain unavailable.
8. Optionally adapt a compiled LangGraph graph with `agentrix[langgraph]` (M2.4); graph calls to managed tools use the same simulation, recording, replay, and regression boundary.
9. Execute durable workflows and inspect them in a local UI (M3–M5).

M1.6 returns a final scenario status and typed invocation outcome, evaluates assertions only against actual run evidence, and persists a redacted, bounded report atomically. M1.7 completes the offline scenario CLI and reproducible refund demonstrations. M2.1 adds opt-in, versioned recording at Agentrix's registered-tool boundary; M2.2 adds strict replay through that boundary without invoking tool handlers; M2.3 compares replayed interactions and output against source evidence; M2.4 optionally adapts compiled LangGraph graphs; M2.5 adds managed model/retrieval calls and offline RAG reliability scenarios.

## Milestones

| Milestone | Goal | Status |
|---|---|---|
| M1 | Python SDK, scenario validation, stateful simulation, faults, assertions, CLI | Complete locally; hosted CI pending |
| M2 | Recording, strict replay, regression, LangGraph and LLM/RAG integrations | Complete locally; hosted CI pending |
| M3 | Rust durable execution engine, Axum APIs, PostgreSQL recovery | Not started |
| M4 | Tool permissions, approvals, audit and isolation | Not started |
| M5 | OpenTelemetry and React dashboard | Not started |
| M6 | Redis Streams, distributed workers, scale benchmarks | Not started |

See [ROADMAP.md](ROADMAP.md) and [M1 implementation plan](docs/M1_IMPLEMENTATION_PLAN.md).
See [M2 release readiness](docs/M2_RELEASE_READINESS.md) for audited limitations and verification evidence.

## Architecture

M1–M2 remain Python-first for the SDK, agent integrations, scenario validation, local testing, simulation, evaluation, recording, and replay. M3 introduces a Rust control plane (Tokio and Axum) that persists durable workflow state in PostgreSQL and communicates with Python agent workers over versioned HTTP/JSON. Redis Streams is added only in M6 as non-authoritative coordination. LangGraph/LangChain remain optional Python adapters, not foundational dependencies.

See [ARCHITECTURE.md](ARCHITECTURE.md), [product specification](docs/PRODUCT_SPEC.md), and [technology stack](docs/TECH_STACK.md).

## Development setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

The refund scenario YAML files are repository examples under `scenarios/examples/`; they are not included in the SDK wheel. Run the quickstart from an Agentrix source checkout or provide your own scenario file.

**Windows PowerShell:**
```powershell
uv sync --locked --all-packages
uv run agentrix --help
uv run agentrix validate scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml --record
$unsafeRecordOutput = uv run agentrix test scenarios/examples/refund-unsafe.yaml --record 2>&1
$unsafeRecordingId = ($unsafeRecordOutput | Select-String '^Recording ID: ([0-9a-f-]{36})$').Matches[0].Groups[1].Value
uv run agentrix replay $unsafeRecordingId
uv run agentrix regress $unsafeRecordingId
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

LangGraph is optional. To run its examples and integration tests, install the
extra from the source checkout. For an installed SDK, use
`pip install 'agentrix[langgraph]'`.

```powershell
uv sync --locked --all-packages --all-extras
uv run agentrix test scenarios/examples/refund-langgraph-safe.yaml
```

```sh
uv sync --locked --all-packages --all-extras
uv run agentrix test scenarios/examples/refund-langgraph-safe.yaml
```

**Linux/macOS:**
```sh
uv sync --locked --all-packages
uv run agentrix --help
uv run agentrix validate scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml
uv run agentrix test scenarios/examples/refund-safe.yaml --record
unsafe_record_status=0
unsafe_record_output=$(uv run agentrix test scenarios/examples/refund-unsafe.yaml --record 2>&1) || unsafe_record_status=$?
test "$unsafe_record_status" -eq 1
unsafe_recording_id=$(printf '%s\n' "$unsafe_record_output" | sed -n 's/^Recording ID: //p' | head -n 1)
uv run agentrix replay "$unsafe_recording_id"
uv run agentrix regress "$unsafe_recording_id"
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

The LangGraph refund examples use the same local scenarios and simulator. The
unsafe graph retries without a stable idempotency key and fails with two
committed effects; the safe graph reuses a key and passes with one effect. For
SDK integrations, wrap a compiled graph in `LangGraphAgent` and either call
`runtime.context.tools.call(...)` in nodes or pass `make_agentrix_tools(app.tools)`
to a LangGraph `ToolNode`. See `docs/API_DESIGN.md` for mapping and isolation.

### Offline RAG reliability demo

The support-policy example uses a local fixture retriever and deterministic
model provider. It demonstrates a grounded answer, safe insufficient-evidence
responses, stale/conflicting evidence, unsupported citations, and injected
provider/retrieval failures without network access:

```powershell
uv run agentrix test scenarios/examples/support-policy-grounded.yaml --record
uv run agentrix test scenarios/examples/support-policy-empty-retrieval.yaml
uv run agentrix test scenarios/examples/support-policy-stale.yaml
uv run agentrix test scenarios/examples/support-policy-conflicting.yaml
uv run agentrix test scenarios/examples/support-policy-unsupported-citation.yaml
```

```sh
uv run agentrix test scenarios/examples/support-policy-grounded.yaml --record
uv run agentrix test scenarios/examples/support-policy-empty-retrieval.yaml
uv run agentrix test scenarios/examples/support-policy-stale.yaml
uv run agentrix test scenarios/examples/support-policy-conflicting.yaml
uv run agentrix test scenarios/examples/support-policy-unsupported-citation.yaml
```

The unsupported-citation scenario intentionally exits `1`; provider timeout
and malformed-output scenarios exit `2`. To replay or regress a recorded RAG
run, use the printed recording ID with the existing `agentrix replay` and
`agentrix regress` commands. New recordings tag tool, model, and retrieval
boundaries in schema v2; strict replay reuses the single ordered cursor and
never calls providers/retrievers. Replaying prompts/documents that are redacted
or unavailable fails closed. Citation checks validate ID membership only, not
semantic grounding.

The core install does not require OpenAI. To opt into live calls manually,
install `pip install 'agentrix[openai]'`, set `OPENAI_API_KEY` and
`AGENTRIX_OPENAI_MODEL`, then explicitly set `AGENTRIX_MODEL_PROVIDER=openai`
before running the reference plugin. PowerShell:

```powershell
$env:OPENAI_API_KEY = "<your-key>"
$env:AGENTRIX_MODEL_PROVIDER = "openai"
$env:AGENTRIX_OPENAI_MODEL = "<provider-model-id>"
uv run agentrix test scenarios/examples/support-policy-grounded.yaml
```

Linux/macOS:

```sh
export OPENAI_API_KEY='<your-key>'
export AGENTRIX_MODEL_PROVIDER=openai
export AGENTRIX_OPENAI_MODEL='<provider-model-id>'
uv run agentrix test scenarios/examples/support-policy-grounded.yaml
```

Live provider requests can contain prompts and retrieved documents and may be
retained by the provider under its policies. Do not put credentials in scenario
files. Agentrix field-name redaction does not detect secrets embedded in free
text, and direct calls outside managed APIs are not recorded, fault-injected,
limited, or blocked during replay.

`--record` writes a versioned, redacted recording under
`.agentrix/recordings/<recording-id>/recording.json` and prints its ID/path.
Recording includes canonical agent input and covers only calls through registered
Agentrix tools; direct network or provider calls are outside the capture boundary.
`agentrix replay <recording-id>` runs the recorded agent against a replay-only
tool boundary. Exit `0` means the recorded interaction sequence was consumed
exactly, `1` means divergence, and `2` means invalid/unavailable capture data,
missing plugin, or agent error. The safe refund recording contains redacted
idempotency keys and therefore intentionally fails replay preflight. Redacted
values are never replaced with placeholders or live calls.

`agentrix regress <recording-id>` runs that strict replay and compares the
ordered managed interactions plus agent output from the linked source run
report. It exits 0 for a match of required evidence, 1 for a detected regression
or interaction divergence, and 2 when required evidence is unavailable or an
input/plugin/replay error occurs. Assertions and final state are explicitly
unavailable because replay does not recreate state or reevaluate source
assertions. Use `--json` for machine-readable, value-free evidence and repeat
`--require assertions` or `--require final_state` to make their unavailability
fail the command.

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
