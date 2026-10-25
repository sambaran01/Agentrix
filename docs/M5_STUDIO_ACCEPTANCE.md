# M5.2 Developer Studio Acceptance

**Evidence date:** 2026-10-25. This report covers local verification of the
roadmap-defined M5.2 scope: workflow graph/DAG editing, local M2 replay
comparison inspection, and persisted per-workflow metrics. The proposed Agent
Testing Workbench is a different scope; the user chose the checked-in roadmap.
The approved design and implementation plan are under `docs/superpowers/`.

## Gate verdicts

| Gate | Verdict | Evidence or remaining requirement |
|---|---|---|
| M5.2 local technical acceptance | **ACCEPTED LOCALLY** | Real-process/browser acceptance, PostgreSQL-backed Rust and Python suites, frontend tests/build, independent reviews, and final diff check passed. |
| Release-security approval | **BLOCKED** | `uv audit --locked` exits 1 with eight Chroma vulnerability records across `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`; no fix versions are reported. No exception or risk acceptance was added. |
| Hosted CI verification | **UNVERIFIED** | No successful hosted run for this change has been verified. |
| Production readiness | **NOT ASSESSED** | Local acceptance is not a deployment or security approval. |

## Architecture and contracts

The existing Rust coordinator and PostgreSQL database remain authoritative for
durable workflow state. `POST /v1/workflows` accepts either the old ordered
step format, where every `depends_on` field is omitted, or graph mode, where
every step has an explicit ID and `depends_on` list. An empty list denotes a
root. Mixed presence and invalid topology are rejected before workflow rows
are written. Migration `0009_workflow_step_dependencies.sql` backfills old
workflows as ordinal predecessor chains and constrains edges to one workflow.
`GET /v1/workflows/{id}/graph` projects bounded node IDs, order, and edges;
`GET /v1/workflow-handlers` projects allowlisted handler IDs with bounded
pagination. Neither graph route exposes step input or output values.

An edge is a readiness condition: all prerequisites must complete before a
dependent step may be claimed. Ready nodes use stable ordinal tie-breaking.
The coordinator still permits **one active step per workflow**. Branches do
not run in parallel, predecessor output is not implicitly passed to a child,
and submitted runs cannot be edited. Attempts, leases, fencing, cancellation,
and retry history remain in the existing durable execution model.

The Python durable client carries the same omission-versus-explicit-root
contract. The React console adds a New workflow authoring page and a persisted
execution-graph panel on workflow detail. The graph panel reads dependencies
from PostgreSQL and states from the authoritative workflow API; it does not
infer edges from diagnostic spans or merge the graph into the timeline.

M2 regression comparison stays in the Python SDK. The opt-in
`agentrix regress <recording-id> --save-artifact` writes a schema-versioned,
value-free result under `.agentrix/regressions/` with a 1 MiB serialized
limit. The Replay comparison page accepts a user-selected local JSON file,
validates the version and structure, and renders `MATCH`, `REGRESSION`, or
`UNAVAILABLE` evidence as escaped text. The browser neither executes replay
nor uploads or stores the imported artifact. M2 recordings are not M4/M5
durable workflow traces. Strict replay covers Agentrix-managed calls and
still invokes trusted registered agent code; it is not an operating-system or
general network sandbox. Assertion and final-state comparison remain
unavailable.

## Persisted metrics and unavailable values

The existing `GET /v1/workflows/{id}/metrics` route derives per-workflow
counts and durations from persisted attempt and diagnostic-span rows. The
database-backed metric test controlled those timestamps and checked a 2,400
ms mean attempt duration, 400 ms mean claim latency, 2,000 ms mean step
execution duration, and tool/model/retrieval means of 2/3/5 ms. It checked
span counts and `null` queue-wait and result-submission latency. The test
passed against the disposable PostgreSQL instance. These are fixture values,
not measured platform performance.

The console labels metrics as one-workflow aggregates, not global rates.
Queue-wait and result-submission latency cannot be calculated unambiguously
from the current persisted boundaries. A cost estimate remains unavailable:
the durable record does not contain token usage or a versioned provider/model
pricing source. The UI must not substitute duration, model name, or call count
as cost.

## Real-process and browser evidence

The 2026-10-25 browser runner command was:

```powershell
uv run python web/e2e/launch_browser_acceptance.py `
  --manual-restart-controls --wait-minutes 10
```

It exited 0 after starting disposable PostgreSQL 18.6 with pgvector 0.8.7,
one loopback Rust coordinator, one independent Rust worker, two independent
Python workers, and Vite. All three workers registered before submission.
The browser submitted graph workflow
`c76cf9c2-17bb-4764-b419-9a303e3a40e6` with a Rust `json.identity` root
and a Python `python.agent.echo` child. Both persisted as `COMPLETED` with
two attempts, distinct worker IDs, dependency edges, a 17-entry timeline,
and two attributed diagnostic spans. Reload preserved the graph and result.
The trace was labeled partial rather than treated as complete evidence.

The browser imported actual Python CLI artifacts for all three regression
statuses. The `REGRESSION` artifact showed a `/revision` missing-key
difference; `UNAVAILABLE` kept assertion and final-state limitations visible.
The existing RAG view showed retrieval fault and evaluation evidence without
fabricating ranking metrics. The coordinator was disconnected and reconnected
while the workers remained running: the browser showed unavailable then ready,
all three worker heartbeats advanced without registration-generation
regression, and a new Python workflow completed after reconnection.

The runner removed its task-owned container and temporary credentials on
exit. Sanitized logs remain under ignored
`target/m51-browser-acceptance/2e5d8f28e55e/`. Browser console warnings and
errors were empty. The separately provisioned M5.2 database container and
temporary DSN file were removed after database-gated verification.

## Automated checks

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | Passed after a formatting-only correction in the metrics test. |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | Passed. |
| `cargo test --locked --workspace` with `AGENTRIX_TEST_DATABASE_URL` | **186 passed, 0 failed, 10 ignored**. Database-gated tests ran; the ten ignored fault/process cases were not counted as passed. |
| `cargo build --locked --workspace --release` | Passed. |
| `uv sync --locked --all-packages --all-extras` | Passed; 124 packages resolved, 121 checked. |
| `uv run ruff check .` | Passed. |
| `uv run ruff format --check .` | Passed; 191 files checked. |
| `uv run mypy packages/python-sdk/src` | Passed; 96 source files checked. |
| `uv run pytest` with disposable durable/pgvector DSNs | **442 passed, 2 skipped** of 444 collected after explicitly building `cargo build --locked -p agentrix-coordinator --features test-support` for the Python durable E2E process test. An earlier run had 441 passed, 2 skipped, and one `invalid_workflow` failure for local `test.ambiguous`; the provenance of that run's coordinator binary was not established, so the earlier failure is not classified as a product defect or as a proven stale-binary cause. No product behavior was changed for this rerun. |
| `npm --prefix web run typecheck` | Passed. |
| `npm --prefix web run lint` | Passed. |
| `npm --prefix web test -- --run --pool=forks --maxWorkers=1` | **114 passed in 18 files**. |
| `npm --prefix web run build` | Passed; JavaScript 404.65 kB and CSS 47.17 kB. |
| `uv audit --locked` | Exit 1; four unique Chroma advisories, eight records, no fix versions. |
| `git diff --check` | Passed for the whole tracked change. |

## Security and remaining limits

The console and coordinator remain a local loopback developer deployment,
without hosted multitenant authentication. No worker token is placed in the
browser. Workflow creation accepts registered handler IDs and JSON data,
never Python source, import paths, or shell commands. Imported regression
artifacts are validated, bounded, value-free evidence. Trusted Python code
is not sandboxed. The DAG remains serial within one workflow; there is no
conditional branching, automatic output dataflow, or distributed M2 replay.
Cost estimates, global workflow rates, queue-wait duration, result-submission
latency, and unavailable RAG ranking values remain explicitly unavailable.

Independent review found no remaining high-confidence DAG or durable-client
defect. Frontend review added the authoring skip-link target and labeled
imported artifacts as unverified local files. The typed SDK permits a `MATCH`
artifact with empty evidence, so the importer preserves that schema and does
not manufacture evidence. The final frontend suite and diff check passed.

M5.2 is technically accepted locally. The Python E2E runner requires an
explicitly built test-support coordinator binary; the passing rerun used that
build, but the earlier failing run's binary provenance is unknown. Release
security, hosted CI, and production readiness remain separate decisions.
