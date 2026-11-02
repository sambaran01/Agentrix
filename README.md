# Agentrix

**Build agents. Break them. Trust them.**

Agentrix is a local-first, open-source-oriented developer platform for **testing, simulating, debugging, and durably executing supported AI-agent workflows**. Connect an existing Python agent, run versioned scenarios against stateful simulated tools, inject failures, assert correctness, and inspect structured evidence. Python owns agent execution and testing; the Rust durable coordinator and backend infrastructure begin in M3. M2 adds versioned recording, strict offline replay, and replay-based regression comparison; M4 adds authenticated distributed workers, M7 adds local authorization and durable approvals for supported sensitive operations.

> **Status: M1–M4.6, defined M5.1–M5.2, M6 and M7 technically accepted locally; hosted CI unverified.** Agentrix provides strict scenario validation, sync/async agent invocation, isolated tool simulation, deterministic faults and assertions, bounded local reports and recordings, strict managed-boundary replay, regression checks, optional LangGraph/LangChain integration, offline model/retrieval fixtures, and a PostgreSQL-backed Rust coordinator with bounded retries, stable operation identities, explicit external-effect reconciliation, and authenticated independent workers. M5.1 adds a loopback-only developer console; M5.2 adds workflow DAG authoring and local M2 regression-artifact inspection. Effectful remote Python handlers remain unsupported. Local acceptance does not imply release-security approval or production readiness. Chroma support is disabled following security review. See [M5 studio acceptance](docs/M5_STUDIO_ACCEPTANCE.md), [M5 control-plane acceptance](docs/M5_CONTROL_PLANE_ACCEPTANCE.md), [M4.6 reliability acceptance](docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md), [M6 distributed acceptance](docs/M6_DISTRIBUTED_ACCEPTANCE.md), [M2 release readiness](docs/M2_RELEASE_READINESS.md), and [M3 release readiness](docs/M3_RELEASE_READINESS.md).

Current release-candidate evidence is in
[RC1 acceptance](docs/RC1_RELEASE_ACCEPTANCE.md). RC1 hardens the loopback
coordinator's Host and browser-mutation Origin boundary and verifies local
workflow, M7, Studio, replay, packaging and retrieval paths. Generation-groundedness
still requires an approved local runtime/model; the inactive RSA lockfile advisory
and owner publication decisions remain open. This is not a stable-v1 release claim.

## Who it serves

AI engineers, applied ML engineers, backend developers, and infrastructure teams building agents that use LLMs, tools, RAG, APIs, and long-running workflows.

## LLM engineering in Studio

The local Studio links durable agent execution, provider-backed model
comparison, deterministic RAG scoring, an explicitly acknowledged groundedness
judge, simulation/recovery evidence, and the bounded RAG and prompt-injection
labs. Provider calls are always explicit; credentials stay in trusted server
configuration. Synthetic fixtures do not establish live model quality, and a
prompt-injection scan with no detected indicator is not a security guarantee.
See [LLM capability acceptance and limitations](docs/LLM_CAPABILITIES_ACCEPTANCE.md)
for Studio routes, local setup, provider boundaries, and verification evidence,
and [full LLM engineering acceptance](docs/LLM_ENGINEERING_FULL_ACCEPTANCE.md)
for the latest real-browser evidence and remaining gaps. The current workbench
is a useful local integration surface; it does not yet provide all seven labs
as fully configurable, persisted, owner-scoped workflows.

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
9. Submit supported durable workflows through the optional Python HTTP client (M3.5). M4.3 also allows trusted, locally registered Python handlers to run in independent workers when their `python.*` identifiers are coordinator-allowlisted as pure; this does not make arbitrary local agents durable or authorize external effects.

M1.6 returns a final scenario status and typed invocation outcome, evaluates assertions only against actual run evidence, and persists a redacted, bounded report atomically. M1.7 completes the offline scenario CLI and reproducible refund demonstrations. M2.1 adds opt-in, versioned recording at Agentrix's registered-tool boundary; M2.2 adds strict replay through that boundary without invoking tool handlers; M2.3 compares replayed interactions and output against source evidence; M2.4 optionally adapts compiled LangGraph graphs; M2.5 adds managed model/retrieval calls and offline RAG reliability scenarios.

## Milestones

| Milestone | Goal | Status |
|---|---|---|
| M1 | Python SDK, scenario validation, stateful simulation, faults, assertions, CLI | Complete locally; hosted CI pending |
| M2 | Recording, strict replay, regression, LangGraph and LLM/RAG integrations | Complete locally; hosted CI pending |
| M3 | Rust durable execution engine, Axum APIs, PostgreSQL recovery | M3.1–M3.6 complete locally; hosted CI pending |
| M4 | Distributed worker control plane, RAG reliability, and observability | M4.1–M4.6 technically accepted locally; release security remains blocked by the Rust RSA lockfile advisory; hosted CI unverified |
| M5 | Developer studio | M5.1–M5.2 technically accepted locally; release security remains blocked by the Rust RSA lockfile advisory |
| M6 | Redis Streams, distributed workers, scale benchmarks | Technically accepted locally; release security remains blocked by the Rust RSA lockfile advisory; hosted CI unverified |
| M7 | Local authorization, policy enforcement, durable human approval | Technically accepted locally; release-security and production gates separate |

See [ROADMAP.md](ROADMAP.md) and [M1 implementation plan](docs/M1_IMPLEMENTATION_PLAN.md).
See [M2 release readiness](docs/M2_RELEASE_READINESS.md) for audited limitations and verification evidence.
See [M3 release readiness](docs/M3_RELEASE_READINESS.md) for durable-execution verification, crash evidence, performance observations, and release blockers.

## Architecture

M1–M2 remain Python-first for the SDK, agent integrations, scenario validation, local testing, simulation, evaluation, recording, and replay. M3 establishes a Rust control plane (Tokio and Axum) with PostgreSQL-backed workflow state; M3.3 runs registered Rust step handlers and M4.3 adds allowlisted pure Python handlers over the authenticated worker protocol. Redis Streams is added only in M6 as non-authoritative coordination. LangGraph/LangChain remain optional Python adapters, not foundational dependencies.

See [ARCHITECTURE.md](ARCHITECTURE.md), [product specification](docs/PRODUCT_SPEC.md), and [technology stack](docs/TECH_STACK.md).

### M5 local developer studio

The React/TypeScript dashboard reads workflow lists, timelines, attempts,
traces, explanations, worker projections, retrieval/evaluation diagnostics,
and coordinator health from the Rust coordinator. It keeps PostgreSQL as the
only durable workflow store. Start a coordinator on loopback, then run
`npm ci` and `npm run dev -- --host 127.0.0.1` from `web/`; set
`AGENTRIX_CONSOLE_COORDINATOR_URL` only when the coordinator uses a different
loopback address than `127.0.0.1:8080`. See
[`docs/M5_CONTROL_PLANE_ACCEPTANCE.md`](docs/M5_CONTROL_PLANE_ACCEPTANCE.md)
for the complete local setup and acceptance commands. The console is not a
hosted or multi-user service. RAG ranking metrics and host resource metrics
remain unavailable unless the backend persists them.

An optional local Python Studio API adds a separate Simulation Lab, provider
registry, deterministic RAG evaluation, model comparison, and explicitly
confirmed groundedness judging. Start it from the repository root with
`uv run agentrix studio serve`; the Vite app proxies `/studio-api` only to a
loopback target. Live provider calls remain disabled by default. The Models &
Providers page shows metadata without probing; local model checks and the
one-token test run only after an operator asks, and the test requires a second
confirmation. See [Studio API](docs/STUDIO_API.md),
[Studio security](docs/STUDIO_SECURITY.md), [RAG pipeline](docs/RAG_PIPELINE.md),
[RAG evaluation](docs/RAG_EVALUATION.md), [model comparison](docs/MODEL_COMPARISON.md),
[AI expansion acceptance report](docs/AI_CAPABILITIES_ACCEPTANCE.md),
[OpenAI live testing](docs/OPENAI_LIVE_TESTING.md), and [Ollama setup](docs/OLLAMA_PROVIDER.md).

The separate multi-provider initiative adds optional Gemini, Anthropic and
OpenRouter adapters through the existing managed model registry, plus Gemini
retrieval embeddings. See [provider architecture](docs/MULTI_PROVIDER_ARCHITECTURE.md),
[configuration](docs/PROVIDER_CONFIGURATION.md) and
[acceptance gates](docs/MULTI_PROVIDER_ACCEPTANCE.md). Contract tests use mocked
SDK responses; they do not establish live inference or semantic quality.
The bounded Gemini live suite is excluded by default and requires explicit
approval, credentials and opt-in. Anthropic/OpenRouter live calls remain gated.

AWS Bedrock is available as an optional `agentrix[bedrock]` provider using the
existing managed-model, recording/replay, Studio, and embedding contracts. It
supports explicit `api_key` (both short- and long-term Bedrock keys), `iam`,
and `aws_profile`/IAM-role authentication via `AGENTRIX_BEDROCK_AUTH_MODE`.
Configure only in the ignored local `.env`/AWS credential store and launch
explicitly with `uv run --env-file .env`; the console is read-only and exposes
no credentials. Omitted mode preserves legacy SDK selection. Live AWS
authentication remains unverified; availability checks use the selected mode
only where the SDK advertises support, without fallback. See the linked
configuration guide for complete blocks.
It supports capability-declared Converse/ConverseStream models and only the
explicitly tested InvokeModel schemas; it does not claim compatibility with
every Bedrock model. Mocked acceptance passes, while real AWS inference and the
database-backed browser workflow remain gated. See [Bedrock architecture](docs/BEDROCK_ARCHITECTURE.md),
[configuration](docs/BEDROCK_CONFIGURATION.md), and
[acceptance evidence](docs/BEDROCK_ACCEPTANCE.md).

The three-mode authentication implementation, offline test counts, actual
read-only browser checks and pending live-AWS limits are recorded in
[Bedrock authentication acceptance](docs/BEDROCK_AUTH_ACCEPTANCE.md).

M5.2 extends the same console with **New workflow** authoring for an explicit
dependency DAG and a **Replay comparison** page for local M2 regression
artifacts. In graph mode, every step has an ID and a `depends_on` list; an
empty list is a root. Dependencies gate readiness, while this coordinator
still runs at most one step per workflow at a time. Each step has its own
fixed JSON input; predecessor outputs are not automatically passed to it.
Submitting the graph creates a new immutable workflow. The detail page reads
persisted edges and authoritative step states from PostgreSQL.

For local replay comparison, run
`uv run agentrix regress <recording-id> --save-artifact` and select the
resulting JSON file on the console's Replay
comparison page. The CLI writes a versioned, value-free result under
`.agentrix/regressions/`. Import only reads that file in the browser; it does
not execute Python, upload the artifact, or turn a durable workflow trace into
an M2 replay recording. Strict replay still executes the trusted registered
agent and covers Agentrix-managed calls only. Assertion and final-state
comparison remain unavailable.

The full Python suite passed 442 tests with 2 skips against disposable
PostgreSQL/pgvector after an explicit test-support coordinator build. M5.2
is technically accepted locally. The workflow detail metrics are per-workflow aggregates from persisted
attempts and diagnostic spans. Queue-wait and result-submission latency are
unavailable. Cost estimates are unavailable because the durable record has
neither token usage nor a versioned pricing source. See
[`docs/M5_STUDIO_ACCEPTANCE.md`](docs/M5_STUDIO_ACCEPTANCE.md) for current
verification evidence and limitations.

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

Chroma is disabled because its current dependency path has unresolved security
advisories. The `rag` aggregate extra installs the supported Qdrant and pgvector
adapters; choose `qdrant`, `pgvector`, `openai`, `ollama`, and `studio`
individually when you need only a subset. The `chroma` extra is unavailable.

```powershell
uv sync --locked --all-packages --extra langgraph
uv run agentrix test scenarios/examples/refund-langgraph-safe.yaml
```

```sh
uv sync --locked --all-packages --extra langgraph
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

### Integrated AI capabilities quickstart

Install the loopback Studio API dependencies and run a deterministic simulation:

```powershell
uv sync --locked --all-packages --extra studio
uv run agentrix test scenarios/examples/refund-safe.yaml
```

To use the browser console, start the Studio API in one terminal and the Vite
frontend in another:

```powershell
uv run agentrix studio serve
```

```powershell
cd web
npm ci
npm run dev
```

Open the loopback URL printed by Vite. The Simulation Lab calls the local Studio
API; live provider calls remain disabled unless explicitly enabled. For durable
workflows, start a local PostgreSQL-backed coordinator as described in
[Durable coordinator client](#durable-coordinator-client-m35), then inspect
workflows and traces in the same dashboard.

Run the reproducible semantic-RAG wiring and metric fixture with the optional
Qdrant client:

```powershell
uv sync --locked --all-packages --extra qdrant
uv run python examples/rag/semantic_qdrant.py
```

The checked-in example uses in-memory Qdrant, deterministic fixture embeddings,
and an offline answer provider by default; this is not a live semantic quality
measurement. To opt into real embeddings or inference, follow
[Local semantic RAG pipeline](docs/RAG_PIPELINE.md),
[Ollama provider](docs/OLLAMA_PROVIDER.md), and
[OpenAI live testing](docs/OPENAI_LIVE_TESTING.md). Use an already-installed
Ollama model. Agentrix never downloads one, and OpenAI live calls may incur cost.

### Agent plugins

The CLI resolves `scenario.agent` against installed Python entry points in the `agentrix.agents` group. Each selected entry point must load a synchronous registration function that calls `app.register_agent(...)` and explicitly registers any simulated tools it needs. Installed Python code is trusted code: this mechanism is not a sandbox. Do not run scenarios that select agent packages you do not trust.

## Rust coordinator foundation (M3.1)

M3.1 adds a stable-Rust Cargo workspace and a stateless Axum coordinator. The
`agentrix-core` crate contains shared typed UUID identifiers; the
`agentrix-coordinator` binary loads configuration, serves health/version routes,
and emits structured request logs. It does not persist workflows, schedule
steps, connect to PostgreSQL, or start Python workers. `health/ready` reports
only that this coordinator process can serve requests.

## Durable coordinator client (M3.5)

The optional `agentrix[durable]` extra installs HTTPX for the async Python client.
It talks to the Rust coordinator's versioned `/v1` HTTP/JSON API; it does not
start Rust, PostgreSQL, or workers. The current binary accepts the Rust handler
`json.identity`; Python functions and local YAML scenarios are not serialized
or dispatched into Rust.

```python
import asyncio
from agentrix.durable import AsyncDurableClient, DurableStepInput


async def main() -> None:
    async with AsyncDurableClient("http://127.0.0.1:8080") as client:
        workflow = await client.create_workflow(
            name="copy-value",
            steps=[
                DurableStepInput(
                    name="copy",
                    handler_id="json.identity",
                    input={"value": 42},
                )
            ],
        )
        completed = await client.wait_for_workflow(workflow.id, timeout=30)
        outputs = await client.list_results(completed.id)
        print(completed.status, outputs[0].output)


asyncio.run(main())
```

Install with `pip install 'agentrix[durable]'`. Configure and start a local
coordinator with PostgreSQL and execution enabled as documented in
`docs/API_DESIGN.md`. Workflow creation POSTs are not automatically retried: a
connection timeout has an ambiguous outcome, not a proof of failed creation.
The SDK's bounded wait helper reports client timeout separately from workflow
status. The default coordinator bind remains loopback and unauthenticated.

For a source checkout with a local PostgreSQL database already created, start
the coordinator in one terminal:

```powershell
$env:AGENTRIX_DATABASE_URL = "postgres://postgres:password@127.0.0.1:5432/agentrix_test"
$env:AGENTRIX_PERSISTENCE_MODE = "postgres"
$env:AGENTRIX_EXECUTION_MODE = "enabled"
cargo run -p agentrix-coordinator
```

Then use the Python CLI from another terminal:

```powershell
uv sync --locked --all-packages --extra durable
uv run agentrix durable submit examples/durable/identity-workflow.json
uv run agentrix durable status <workflow-id>
uv run agentrix durable steps <workflow-id>
uv run agentrix durable results <workflow-id>
uv run agentrix durable events <workflow-id>
```

Linux/macOS use the same coordinator variables with `export` and the same
`uv run agentrix durable ...` commands. Set `AGENTRIX_COORDINATOR_URL` or pass
`--coordinator-url` before the command group when using a deliberately
configured remote service. The default coordinator itself remains loopback-only.

Install the stable Rust toolchain with [rustup](https://rustup.rs/) and Cargo.
No Docker, PostgreSQL, Redis, or Python package changes are required to start
the coordinator.

**Windows PowerShell:**

```powershell
cargo fmt --all -- --check
cargo test --workspace
cargo run -p agentrix-coordinator
```

In a second PowerShell window:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health/live
Invoke-RestMethod http://127.0.0.1:8080/health/ready
Invoke-RestMethod http://127.0.0.1:8080/version
```

**Linux/macOS:**

```sh
cargo fmt --all -- --check
cargo test --workspace
cargo run -p agentrix-coordinator
```

In a second terminal, run `curl http://127.0.0.1:8080/health/live`,
`curl http://127.0.0.1:8080/health/ready`, or
`curl http://127.0.0.1:8080/version`.

Stateless health responses are `{"status":"live"}` and `{"status":"ready"}`. The
version response is `{"service":"agentrix-coordinator","version":"0.1.0"}`
(the version follows the coordinator crate metadata). Unknown routes and
unsupported methods return a stable JSON error envelope. The service binds only
to a loopback IP; remote binding is rejected until authentication is
implemented.

Configuration is environment-only and validated before binding:

| Variable | Default | Allowed values |
|---|---|---|
| `AGENTRIX_HTTP_ADDR` | `127.0.0.1:8080` | Loopback IP and valid port |
| `AGENTRIX_SERVICE_NAME` | `agentrix-coordinator` | Non-empty, at most 128 Unicode characters, no leading/trailing whitespace or control characters |
| `AGENTRIX_LOG_LEVEL` | `info` | `trace`, `debug`, `info`, `warn`, `error` |
| `AGENTRIX_ENVIRONMENT` | `local` | `local`, `development`, `test`, `production` |
| `AGENTRIX_SHUTDOWN_TIMEOUT_SECS` | `30` | Integer from 1 through 300 |
| `AGENTRIX_LOG_FORMAT` | `pretty` | `pretty` or `json` |
| `AGENTRIX_PERSISTENCE_MODE` | `stateless` | `stateless` or `postgres`; PostgreSQL must be explicit |
| `AGENTRIX_DATABASE_URL` | Unset | PostgreSQL URL required in persistent mode; never logged |
| `AGENTRIX_DATABASE_POOL_SIZE` | `16` | Integer from 1 through 100 |
| `AGENTRIX_DATABASE_CONNECT_TIMEOUT_SECS` | `5` | Integer from 1 through 300 |
| `AGENTRIX_DATABASE_OPERATION_TIMEOUT_SECS` | `10` | Integer from 1 through 300; PostgreSQL statement timeout |
| `AGENTRIX_DATABASE_MIGRATION_MODE` | `apply` | `apply` or `verify` |
| `AGENTRIX_EXECUTION_MODE` | `disabled` | `disabled` or `enabled`; enabled requires PostgreSQL persistence |
| `AGENTRIX_WORKER_CONCURRENCY` | `4` | Integer from 1 through 64 |
| `AGENTRIX_WORKER_POLL_INTERVAL_MS` | `250` | Integer from 20 through 5,000 |
| `AGENTRIX_WORKFLOW_LEASE_SECS` | `30` | Integer from 3 through 600 |
| `AGENTRIX_WORKFLOW_HEARTBEAT_SECS` | `5` | Integer from 1 through 199 and less than one third of lease duration |
| `AGENTRIX_STEP_HANDLER_TIMEOUT_SECS` | `300` | Integer from 1 through 3,600 |

For example, set `$env:AGENTRIX_LOG_FORMAT = "json"` in PowerShell or
`export AGENTRIX_LOG_FORMAT=json` on Linux/macOS for structured JSON logs. Logs
include request method, matched route label, status, and latency; unknown paths
are normalized to `/unmatched`. Query strings, headers, and bodies are omitted.
If startup reports an address-in-use error, choose another
loopback port, for example `127.0.0.1:8081`; malformed environment values fail
startup instead of falling back silently. Ctrl+C is supported on Windows and
Unix. Unix additionally handles SIGTERM. Shutdown drains active requests until
the configured deadline; requests still active at the deadline may be dropped.

## PostgreSQL workflow state (M3.2)

Stateless mode remains the default and requires no PostgreSQL. Persistent mode
is explicit and never falls back to memory:

**Windows PowerShell**

```powershell
$env:AGENTRIX_PERSISTENCE_MODE = "postgres"
$env:AGENTRIX_DATABASE_URL = "postgres://agentrix:YOUR_PASSWORD@127.0.0.1:5432/agentrix"
$env:AGENTRIX_DATABASE_MIGRATION_MODE = "apply"
cargo run -p agentrix-coordinator
```

**Linux/macOS**

```sh
export AGENTRIX_PERSISTENCE_MODE=postgres
export AGENTRIX_DATABASE_URL='postgres://agentrix:YOUR_PASSWORD@127.0.0.1:5432/agentrix'
export AGENTRIX_DATABASE_MIGRATION_MODE=apply
cargo run -p agentrix-coordinator
```

Create the database and user through your local PostgreSQL installation before
starting the service. Keep credentials in environment/secret management; the
coordinator redacts the URL in debug output and never logs it. `apply`
(the default) runs embedded SQLx migrations; `verify` requires the
exact migration versions and checksums to be installed. Pool size defaults to
16 (1–100), connect timeout to 5 seconds, and database statement timeout to 10
seconds (both configurable from 1–300 seconds). Database timestamps are
`TIMESTAMPTZ`; event sequence, not timestamp, defines order.

The local, unauthenticated workflow API is available only on the loopback-bound
coordinator:

```http
POST /v1/workflows
Content-Type: application/json

{"name":"refund-check","input":{"order_id":"order-123"},"steps":[{"name":"lookup","input":{"source":"fixture"}}]}
```

The response returns generated run/step identifiers through workflow metadata,
status, timestamps, and versions. Read with `GET /v1/workflows/{run-id}`,
`GET /v1/workflows/{run-id}/steps?limit=50&offset=0`, and
`GET /v1/workflows/{run-id}/events?limit=50&after_sequence=0`. Events are
ordered by sequence. HTTP responses deliberately omit workflow/step input and
output payloads. Request JSON is bounded; workflow aggregate JSON is limited
to 1 MiB and each workflow to 256 steps.

Creation writes the run, initial steps, and creation events in one transaction.
In metadata-only mode, M3.2 transitions remain repository-level operations:
PENDING → RUNNING/CANCELLED and RUNNING → COMPLETED/FAILED/CANCELLED.
PostgreSQL is authoritative; restart preserves queryable metadata and events.

### Sequential execution and retry safety (M3.3–M3.4)

Execution is deliberately opt-in and requires PostgreSQL:

**Windows PowerShell**

```powershell
$env:AGENTRIX_PERSISTENCE_MODE = "postgres"
$env:AGENTRIX_DATABASE_URL = "postgres://agentrix:YOUR_PASSWORD@127.0.0.1:5432/agentrix"
$env:AGENTRIX_EXECUTION_MODE = "enabled"
$env:AGENTRIX_WORKER_CONCURRENCY = "2"
cargo run -p agentrix-coordinator
```

**Linux/macOS**

```sh
export AGENTRIX_PERSISTENCE_MODE=postgres
export AGENTRIX_DATABASE_URL='postgres://agentrix:YOUR_PASSWORD@127.0.0.1:5432/agentrix'
export AGENTRIX_EXECUTION_MODE=enabled
export AGENTRIX_WORKER_CONCURRENCY=2
cargo run -p agentrix-coordinator
```

Execution-mode submissions must have at least one step, and every step must
include a registered handler ID. The coordinator binary includes the local
`json.identity` handler, which returns its input as output:

```http
POST /v1/workflows
Content-Type: application/json

{"name":"copy-demo","input":{},"steps":[{"name":"copy","handler_id":"json.identity","input":{"message":"hello"}}]}
```

The in-process Tokio worker pool runs steps sequentially by declared order.
Each handler receives only its own JSON input; later steps do not implicitly
receive earlier outputs. Inspect status and ordered events using the existing
GET routes, then inspect attempts with
`GET /v1/workflows/{run-id}/steps/{step-id}/attempts`. Cancel a nonterminal run
with `POST /v1/workflows/{run-id}/cancel`.

Workers claim with PostgreSQL leases and fencing tokens. Retry policies are
stored with each step, and attempt limits count all claims, including lease
recovery. Defaults allow no handler-error retries and conservatively treat
handlers as non-repeatable. To opt into retries, configure retryable error
categories and register a handler with matching `PURE`, `PROVIDER_IDEMPOTENT`,
or `RECONCILIABLE` safety. `register()` defaults to `NON_REPEATABLE`.

Every step receives a persisted operation UUID that remains stable across
attempts; attempt IDs and fencing generations change on every claim. Effectful
handlers should declare the operation before calling a provider and record
`CONFIRMED_APPLIED`, `CONFIRMED_NOT_APPLIED`, or `UNKNOWN` evidence. A
reconciliable handler queries provider state; reconciliation never repeats the
action. Unknown outcomes pause the workflow for attention unless the handler's
declared idempotency contract permits a retry. Provider idempotency is only as
strong as the provider's behavior. This is bounded at-least-once execution, not
exactly-once external effects.

Read retry schedules and attempts through the existing workflow APIs. Unknown
external operations can be resolved with an expected operation version and
structured evidence using `POST /v1/workflows/{id}/steps/{step_id}/resolve`.
That unauthenticated administrative route is available only on the loopback
local-development API. M5.2 adds dependency-gated DAG scheduling with serial
dispatch inside each workflow. The Python worker protocol and distributed
worker execution are available for supported pure handlers. The M6 Redis
implementation publishes payload-free loopback wake hints to Rust workers;
PostgreSQL remains the only claim authority and timed HTTP polling handles lost
hints or Redis outages. Remote Redis/TLS is unsupported. Custom Rust handlers
are trusted code, not a sandbox. M6 passed local technical acceptance with
three 1,000-workflow profiles and live Redis recovery evidence. Sampled resource
errors and unavailable recovery timings remain documented; see
[M6 acceptance evidence](docs/M6_DISTRIBUTED_ACCEPTANCE.md). Release security
remains blocked by the unresolved Rust RSA lockfile advisory; hosted CI is
unverified, and production readiness is not assessed.

In persistent mode /health/live remains independent of PostgreSQL, while
/health/ready returns 503 when the database cannot be reached. Execution mode
also requires an active in-process worker pool for readiness. It does not claim
Python worker or distributed scheduler readiness. Local unauthenticated
processes can use the API; do not expose it remotely.

### PostgreSQL integration tests

Rust workspace tests include database-backed acceptance tests. Provide a
dedicated disposable PostgreSQL database named `agentrix_test`; the test
helper rejects other database names and creates/cleans isolated schemas per
test. Never point these tests at a user or production database.

**Windows PowerShell**

```powershell
$env:AGENTRIX_TEST_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
cargo test --workspace
```

**Linux/macOS**

```sh
export AGENTRIX_TEST_DATABASE_URL='postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test'
cargo test --workspace
```

CI provisions its own disposable PostgreSQL service and runs the same
integration suite. Unit tests do not require PostgreSQL, but the full workspace
test command fails visibly if this dedicated database setting is missing.

## Worker control plane (M4.1)

M4.1 adds a separate `agentrix-worker` executable and shared `agentrix-protocol`
crate for `worker-protocol/v1`. This is a registration/control client only:
workers authenticate, advertise Rust runtime capabilities, renew a PostgreSQL-
backed registration lease, and send a final stop status on graceful shutdown.
It does not claim tasks, run handlers, connect to PostgreSQL, or replace the
M3.3 in-process workflow executor. Worker registration leases are independent
of M3 step-execution leases.

For local use, start PostgreSQL and the coordinator in separate PowerShell
terminals (Linux/macOS commands are equivalent with `export`):

```powershell
$env:AGENTRIX_PERSISTENCE_MODE = "postgres"
$env:AGENTRIX_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix"
$env:AGENTRIX_WORKER_CONTROL_PLANE = "enabled"
$env:AGENTRIX_WORKER_AUTH_TOKEN = "<at-least-32-random-characters>"
cargo run -p agentrix-coordinator
```

In another terminal, run a worker with a unique lowercase UUID. Keep the token
out of command history and logs; environment variables here are only a local
development example:

```powershell
$env:AGENTRIX_WORKER_ID = "11111111-1111-4111-8111-111111111111"
$env:AGENTRIX_COORDINATOR_URL = "http://127.0.0.1:8080"
$env:AGENTRIX_WORKER_AUTH_TOKEN = "<same-token-as-coordinator>"
$env:AGENTRIX_WORKER_HANDLER_IDS = "json.identity"
cargo run -p agentrix-worker
```

Set `AGENTRIX_WORKER_ID` to a different UUID for a second process. Inspect
workers with an authenticated request:

```powershell
Invoke-RestMethod -Headers @{ Authorization = "Bearer $env:AGENTRIX_WORKER_AUTH_TOKEN" } `
  http://127.0.0.1:8080/v1/workers
```

**Linux/macOS:** in the coordinator terminal, export the PostgreSQL URL,
`AGENTRIX_WORKER_CONTROL_PLANE=enabled`, and the same high-entropy token, then
run `cargo run -p agentrix-coordinator`. In each worker terminal, export a
unique `AGENTRIX_WORKER_ID`, `AGENTRIX_COORDINATOR_URL=http://127.0.0.1:8080`,
and the token, then run `cargo run -p agentrix-worker`. Query the authenticated
inspection route with `curl -H "Authorization: Bearer $AGENTRIX_WORKER_AUTH_TOKEN" http://127.0.0.1:8080/v1/workers`.

The coordinator defaults to loopback and still rejects remote bind addresses.
The worker requires HTTPS for non-loopback coordinator URLs; TLS termination
and certificate operations are deployment responsibilities. Never send the
shared bearer token over plaintext remote HTTP. Capabilities are descriptive
only in M4.1 and grant no permissions. See [worker protocol API](docs/API_DESIGN.md#worker-control-plane-m41) and [security boundaries](docs/SECURITY.md).

## Remote Rust execution (M4.2)

Remote execution is opt-in and uses the same PostgreSQL claim, retry, lease,
and fencing records as the M3 local executor. Set
`AGENTRIX_EXECUTION_MODE=remote` on the coordinator, enable the authenticated
worker control plane, then opt a worker into execution with
`AGENTRIX_WORKER_EXECUTION_ENABLED=true`. The worker advertises
`task_execution_v1` and its compiled handler identifiers. For example, a
development worker can advertise `json.identity,test.delay`; the latter is a
deterministic test-support handler. Workers never connect to PostgreSQL.

Only coordinator-registered, explicitly remote-safe **pure** handlers are
dispatchable. The initial `json.identity` reference handler is supported;
`test.delay` is included for acceptance tests. Effectful handlers are rejected
because M4.2 does not yet provide a remote external-effect intent/evidence
protocol. A remote worker's capability advertisement is not authorization; the
coordinator intersects it with its own handler registry. Keep the shared token
and binaries within a trusted boundary.

Protocol v1 adds the negotiated `task_execution_v1` feature and authenticated
claim, step-heartbeat, start, and result routes. PostgreSQL atomically claims
one eligible step, records the worker registration generation on its attempt,
and allocates a fencing token. Submission checks both lease domains and stores
an outcome fingerprint receipt in the same transaction as the result. Exact
retries receive a duplicate acknowledgement without a second state transition;
conflicting retries are rejected. `AGENTRIX_EXECUTION_MODE=enabled` (the
default durable mode) retains in-process execution; `remote` prevents local
workers from taking remote-mode workflows.

For local multi-process acceptance, keep the coordinator loopback-only, use an
isolated PostgreSQL database, configure the same high-entropy worker token, and
launch separate worker processes with distinct UUIDs. See
[remote worker API](docs/API_DESIGN.md#remote-task-execution-m42) and the
[execution safety limits](docs/SECURITY.md#remote-task-execution-m42).

## Python remote workers (M4.3)

Python workers reuse the coordinator's authenticated `worker-protocol/v1`
claim, lease, and result routes. PostgreSQL remains authoritative; workers do
not connect to it. Install only the worker runtime with
`pip install 'agentrix[worker]'`. Install `agentrix[worker,langgraph]` or
`agentrix[worker,langchain]` for the optional framework adapters.

The coordinator must run in persistent remote mode and explicitly allow each
Python handler identifier. Example PowerShell configuration:

```powershell
$env:AGENTRIX_PERSISTENCE_MODE = "postgres"
$env:AGENTRIX_DATABASE_URL = "postgres://USER:PASSWORD@127.0.0.1:5432/agentrix_test"
$env:AGENTRIX_EXECUTION_MODE = "remote"
$env:AGENTRIX_WORKER_CONTROL_PLANE = "enabled"
$env:AGENTRIX_WORKER_AUTH_TOKEN = "<at-least-32-random-characters>"
$env:AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST = "python.agent.echo"
cargo run -p agentrix-coordinator
```

In a separate terminal, start an explicitly trusted local registry from the
installed example package:

```powershell
$env:AGENTRIX_WORKER_ID = "11111111-1111-4111-8111-111111111111"
$env:AGENTRIX_COORDINATOR_URL = "http://127.0.0.1:8080"
$env:AGENTRIX_WORKER_AUTH_TOKEN = "<same-token-as-coordinator>"
agentrix worker start --app agentrix.examples.python_worker:build_registry
```

Linux/macOS use the same variables with `export`. For your own code, pass a
trusted `module:attribute` factory returning a `WorkerRegistry`; task JSON can
select only registered `python.*` identifiers and cannot provide import paths
or code. A minimal registration is:

```python
from agentrix.worker import HandlerSafety, WorkerExecutionContext, WorkerRegistry

registry = WorkerRegistry()


@registry.handler("python.agent.echo", safety=HandlerSafety.PURE)
async def echo(payload, context: WorkerExecutionContext):
    return {"echo": payload}
```

Submit a supported durable workflow through the existing Python client:

```python
from agentrix.durable import AsyncDurableClient
from agentrix.durable.models import (
    DurableStepInput,
    HandlerRetrySafety,
    DurableRetryPolicy,
)

async with AsyncDurableClient("http://127.0.0.1:8080") as client:
    workflow = await client.create_workflow(
        name="python-echo",
        steps=[
            DurableStepInput(
                name="echo",
                handler_id="python.agent.echo",
                input={"message": "hello"},
                retry_policy=DurableRetryPolicy(handler_safety=HandlerRetrySafety.PURE),
            )
        ],
    )
    workflow = await client.wait_for_workflow(workflow.id, timeout=30)
```

Only explicitly registered pure handlers are supported remotely. The `pure`
declaration is a trusted-code assertion, not a sandbox or proof of no side
effects. Do not use remote Python handlers for external effects until the
remote intent/evidence/reconciliation contract exists. Graphs must be built
locally without a checkpointer; each invocation gets a fresh in-memory
Agentrix simulation context. Distributed execution does not merge attempts
into M2 recordings and cannot replay unmanaged provider/network calls.

The coordinator remains loopback-bound by default. For non-loopback workers,
use HTTPS and network controls; the shared bearer token grants every holder
the same trusted-worker authority.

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

The repository is licensed under the [Apache License, Version 2.0](LICENSE).
The Python wheel and source distribution include that license text. Each Rust
crate package includes the same root license text. The web package is marked
private and carries the same SPDX license metadata. See the
[packaging acceptance report](docs/RELEASE_PACKAGING_ACCEPTANCE.md) for clean
install and distribution-content evidence.

## M4.4 vector-store and RAG reliability

M4.4 adds vector-store adapters, bounded deterministic embeddings, seeded
retrieval faults, retrieval ranking metrics, evidence-based answer checks, and
versioned RAG comparison reports. Chroma support is disabled because its
dependency path has unresolved advisories. The `chroma` extra is unavailable;
the `rag` aggregate installs Qdrant and pgvector. Migrate Chroma-backed data to
Qdrant or pgvector before upgrading.

For an installed package, install only the adapter you need:

    pip install 'agentrix[qdrant]'
    uv run agentrix test scenarios/examples/support-policy-langgraph-grounded.yaml
    uv run agentrix test scenarios/examples/support-policy-langgraph-retrieval-timeout.yaml

Use agentrix[pgvector] only with an isolated PostgreSQL database where the
vector extension is installed. Vector stores are optional retrieval backends;
they do not replace coordinator PostgreSQL or make network access safe. Qdrant
reports metric-specific scores; pgvector returns the selected distance or
negative-inner-product operator value. Agentrix keeps raw and normalized score
semantics distinct. Ranking metrics deduplicate IDs at first occurrence and
treat unjudged documents as zero relevance; they are unavailable when a query
has no relevance judgments. Citation membership and literal fixture checks
are deterministic checks, not proof of semantic grounding.

Chroma was removed from the supported dependency profile and its adapter now
fails with a migration error before importing Chroma. The locked Python
dependency audit passes after its removal. The Rust RSA advisory remains in
the lockfile but is in an inactive optional SQLx MySQL dependency path; see
[`docs/RELEASE_SECURITY_FINDINGS.md`](docs/RELEASE_SECURITY_FINDINGS.md).
Local M4.4.1 acceptance evidence and the current release/security status are
tracked in [`docs/M4_RAG_ACCEPTANCE.md`](docs/M4_RAG_ACCEPTANCE.md).
Local technical acceptance passes. Release security remains blocked by the
unresolved Rust RSA lockfile advisory described in
[`docs/RELEASE_SECURITY_FINDINGS.md`](docs/RELEASE_SECURITY_FINDINGS.md).

## M4 observability and distributed reliability status

The current M4.5 implementation adds payload-free, attempt-bound diagnostic
summaries for remote Rust/Python workers, optional Rust/Python OpenTelemetry
OTLP export, LangGraph node and LangChain callback summaries, diagnostic
retention, and loopback workflow timeline, trace, metrics, and evidence-based
explanation APIs. Python SDK and `agentrix durable` commands expose those APIs.
Diagnostic evidence is separate from append-only workflow events. `complete`
means the instrumented worker capture reported no drops and all attempts have
root summaries; it does not guarantee coverage of unmanaged operations. M4.5
technical acceptance passed locally. See
[`docs/M4_OBSERVABILITY_ACCEPTANCE.md`](docs/M4_OBSERVABILITY_ACCEPTANCE.md).

M4.6 local technical acceptance remains **not accepted** until the outstanding
process/database fault matrix is exercised and an earlier liveness-test failure
is explained. The local 10/50/100-concurrency and sustained stress profiles
passed, but these measurements are descriptive and do not promise capacity.
See [`docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`](docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md).
Release-security approval remains blocked by the unresolved Rust RSA lockfile
advisory; hosted CI is unverified and production readiness has not been assessed.
LangGraph/LangChain callback coverage remains limited to instrumented APIs.

For RAG regression reports, call compare_rag_evidence with explicit
baseline/candidate metrics, answer checks, and fault-recovery evidence, then
persist with write_rag_report. Missing categories remain UNAVAILABLE; reports
are bounded local evidence, not a durable run system. See docs/API_DESIGN.md
for contracts and limitations.

## M7 — Local authorization, policy enforcement, and durable human approval

M7 adds an approval queue and persisted decision history for opt-in,
policy-bearing workflows. Protected execution remains blocked until a locally
provisioned operator credential authorizes the specific persisted operation.
The console keeps that credential in memory for the active approval view; it
does not store it in localStorage. Approval is permission to attempt execution,
not evidence that a handler was dispatched or an external effect committed.
M7's fourteen local acceptance scenarios passed on 2026-10-28. Its trust model
and contract are recorded in [docs/DECISIONS.md](docs/DECISIONS.md), with fresh
process/browser/effect evidence in [M7 release acceptance](docs/RELEASE_M7_ACCEPTANCE.md)
and the canonical [M7 approval acceptance](docs/M7_APPROVAL_ACCEPTANCE.md).

To provision the single local operator, first set the coordinator's PostgreSQL
environment as described above, then run
`cargo run --locked -p agentrix-coordinator -- operator-credential setup`. The high-entropy credential
is displayed once after it is committed; the browser uses it only in memory.
Use `operator-credential rotate` to replace an existing credential. Keep this
credential separate from worker tokens. Loopback access alone does not authorize
an approval, and this local mode does not provide multi-user identity or RBAC.
## Operational metrics and dashboard provenance

The Overview is powered only by coordinator data backed by persisted execution
records. It does not activate fabricated dashboard data from ?demo=true or a
Vite build flag. A successfully empty database displays empty counts and empty
states; an unavailable coordinator or metric source is shown as unavailable.
Deterministic simulation, fault injection, and strict offline replay remain
supported, but do not masquerade as operational observations. Counts, latency,
retries, queue depth, worker state, approvals, and chart windows follow the
definitions and limitations in docs/REAL_METRICS_ACCEPTANCE.md.

## M8 live integration and release-hardening status

M8 verification used disposable loopback PostgreSQL/pgvector and Redis
services, real Rust coordinator and worker processes, Python worker acceptance,
and browser testing. The full local frontend and language-specific checks pass.
Live OpenAI and Ollama inference remain unavailable in this environment;
the earlier M8 report used fixture and fixed-vector pgvector plumbing. On
2026-10-28 release hardening measured real local BGE/ONNX embeddings and
pgvector retrieval twice, and completed all fourteen local M7 approval scenarios.
Generated-answer groundedness remains pending. Chroma was removed from supported installs;
the Rust RSA lockfile advisory remains unresolved and hosted CI has not been
run. See
[`docs/M8_LIVE_INTEGRATION_ACCEPTANCE.md`](docs/M8_LIVE_INTEGRATION_ACCEPTANCE.md)
for exact results and reproduction commands.

The current [release hardening acceptance](docs/RELEASE_HARDENING_ACCEPTANCE.md)
consolidates fresh security, M7, semantic RAG, clean packaging and frontend evidence.
It does not grant stable-v1 release readiness or claim live cloud-provider testing.
