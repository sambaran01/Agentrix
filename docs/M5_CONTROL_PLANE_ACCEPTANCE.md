# M5.1 Developer Control Plane Acceptance

**Evidence date:** 2026-10-25. This report records local Windows acceptance.
It does not establish hosted CI, release-security approval, or production
readiness.

## Gate verdicts

| Gate | Verdict | Evidence |
|---|---|---|
| M5.1 local technical acceptance | **ACCEPTED LOCALLY** | Real Rust coordinator, PostgreSQL/pgvector, one Rust worker, two Python workers, browser workflow inspection, coordinator outage/recovery, frontend gates, and local Rust/Python regressions passed. |
| Release-security approval | **BLOCKED** | `uv audit --locked` exited 1 with eight records across four unique Chroma advisory IDs and no fix versions. No exception or risk acceptance was added. |
| Hosted CI verification | **UNVERIFIED** | No successful hosted run for this change was available. Local checks do not satisfy the hosted-CI gate. |
| Production readiness | **NOT ASSESSED** | Requires a separate deployment, operations, and security decision. |
| M5.2 | **TECHNICALLY ACCEPTED LOCALLY** | The roadmap-defined workflow DAG, local M2 regression-artifact comparison, and persisted per-workflow metrics passed real PostgreSQL/process/browser acceptance and Rust/Python/frontend regressions. See [M5.2 studio acceptance](M5_STUDIO_ACCEPTANCE.md). Cost estimates remain unavailable; release security and hosted CI remain separate gates. |

## Implementation and subagent workstreams

M5.1 is a read-only local developer console over the existing Rust APIs. The
React/TypeScript/Vite app uses React Router, TanStack Query, and Vitest. The
same-origin `/api` proxy and the browser API client introduce no credentials;
Vite and preview bind to loopback and accept only credential-free loopback
coordinator targets. PostgreSQL remains the only durable workflow database.

Local verification environment: Windows 11 build 26300, Python 3.12.10, Rust
and Cargo 1.99.0, Node.js v26.10.0, npm 12.1.0, PostgreSQL 18.6, and pgvector
0.8.7. The frontend used Vite 8.3.5 and Vitest 5.0.5 from its lockfile.

| Workstream | Delivered |
|---|---|
| Subagent A — backend control-plane APIs | Bounded workflow listing, overview aggregation, safe console worker projections, persisted evaluation activity, query indexes, and PostgreSQL integration tests. |
| Subagent B — frontend architecture | Vite/React/TypeScript app, typed API client, routing, shared states/components, lint/typecheck/test/build setup. |
| Subagent C — workflow observability UI | Workflow explorer/detail, persisted timeline, attempts, trace hierarchy, and evidence-based explanation. |
| Subagent D — workers and RAG UI | Worker registry/detail, retrieval/evaluation evidence, fault filters, and explicit unavailable metrics. |
| Subagent E — security and acceptance | Browser credential/XSS checks and a real-process PostgreSQL browser acceptance launcher. |
| Primary integration | Overview/system pages, integrated route map, docs/roadmap, central review, and fixed coordinator restart port reuse in the acceptance launcher. |

### Pages

- **Overview:** bounded workflow-state counts, recent executions/failures,
  active worker lease summaries, and diagnostic activity.
- **Workflows:** searchable ID/status/time filters and cursor pagination; detail
  pages include summary, timeline, steps/attempts, distributed trace,
  diagnostics, and failure explanation.
- **Workers:** runtime/capability, registration generation, heartbeat and
  lease status, and active-attempt evidence. A lease expiry is not labeled as
  proof that the process is dead.
- **Evaluations:** persisted retrieval/evaluation spans, fault-injection
  evidence, attempt correlation, and citation/evaluation diagnostics.
- **System:** coordinator liveness/readiness and version where available.

The console has no worker drain/resume or execution-administration controls.

## API integration

The UI reuses coordinator workflow detail, step, attempt, event, timeline,
trace, per-workflow metrics, explanation, health, and version APIs. M5.1 adds:

| Route | Use and bounds |
|---|---|
| `GET /v1/workflows` | Stable keyset pagination with bounded limit and validated status/time/ID filters. |
| `GET /v1/console/overview` | Aggregation over a bounded time window; the maximum window is seven days. |
| `GET /v1/console/workers`, `GET /v1/console/workers/{id}` | Read-only safe projection; arbitrary worker metadata is omitted. |
| `GET /v1/console/evaluations` | Bounded cursor feed with allowlisted operation/status/fault filters over persisted diagnostic evidence. |

The new console routes do not replace or weaken authenticated worker-control
routes. They retain the coordinator's existing loopback-only, unauthenticated
local-user trust boundary; the app is not a hosted or multi-user console.

## Timeline, attempt, and trace semantics

The timeline merges persisted workflow events and attempt records in their
stored order and displays diagnostic spans as separate evidence. Workflow and
attempt rows use authoritative persisted occurrence times. Diagnostic spans
use database receipt timestamps when the client does not provide a verified
occurrence time. The UI does not infer missing timestamps or create spans from
status changes. It displays trace completeness as `COMPLETE`, `PARTIAL`, or
`UNAVAILABLE` from backend evidence and keeps worker/attempt/generation/fence
correlation visible. A trace is not a full record of unmanaged framework,
network, or tool activity.

Failure explanation reads the existing evidence-based endpoint and includes
classification, supporting attempt/event/diagnostic evidence, and missing
evidence. It does not expose raw exception bodies or generate speculative
causes.

## Real process and browser acceptance

The runner command was:

```powershell
uv run python web/e2e/launch_browser_acceptance.py `
  --manual-restart-controls --wait-minutes 10
```

It started an isolated disposable PostgreSQL 18.6/pgvector 0.8.7 container,
one loopback Rust coordinator, one independent Rust worker, two independent
Python workers, and the Vite server. All three worker processes were observed
registered before fixture workflows were submitted. The harness seeded and
verified a mixed-language workflow, a deterministic RAG workflow, a failing
workflow, and a live cooperative Python handler.

| Scenario | Result | Browser/process evidence |
|---|---|---|
| Real workflow explorer and detail | PASS | Overview counts and recent rows came from PostgreSQL; workflow summary, attempts, worker attribution, and timeline were displayed. |
| Mixed-language tracing | PASS | Four persisted steps (Rust, Python, LangGraph, LangChain); 11 correlated spans rendered as partial where root coverage was incomplete. |
| RAG evidence | PASS | Healthy fixture citation validated; injected retrieval timeout produced safe abstention; persisted retrieval and evaluation spans were correlated to attempts. Numeric ranking scores correctly displayed “Not recorded.” |
| Failure explanation | PASS | A separate failed workflow showed a persisted `HANDLER_FAILED` explanation, relevant attempt, worker, and evidence identifiers without raw exception text. |
| Worker inspection | PASS | One Rust and two Python worker registrations appeared with generation, capability, heartbeat/lease, and active-attempt data. |
| Coordinator disconnect/reconnect | PASS | The actual coordinator process stopped while PostgreSQL, Vite, and workers stayed up. The system page showed “Coordinator health is unavailable”; after restart on the same port it showed ready. All three worker heartbeats advanced without generation regression, and a new Python workflow completed and appeared with persisted attempt/timeline evidence. |
| Cleanup | PASS | The runner removed its task-owned container and temporary credential directory. No host PostgreSQL service was changed. Sanitized logs remain under ignored `target/m51-browser-acceptance/`. |

The reconnect test found an acceptance-harness defect: a restart selected a
new loopback port while Vite and workers still targeted the original port.
The launcher now preserves the published port, with regression tests for both
initial port allocation and restart reuse. This was a test-harness defect; the
successful final outage/recovery run used the corrected launcher.

## Browser security and accessibility

- Fetches are same-origin `GET` requests with `credentials: omit`; no
  `Authorization` header is attached and neither localStorage nor sessionStorage
  stores credentials.
- Workflow strings containing hostile HTML-shaped text render as text, with no
  injected element.
- Vite and preview bind to `127.0.0.1`; the proxy rejects non-loopback targets
  and URL userinfo. The coordinator remains unauthenticated within its local
  trust boundary, so this is not protection from another local user/process.
- A negative production-build probe with
  `AGENTRIX_CONSOLE_COORDINATOR_URL=https://example.com` failed as expected
  with the loopback-target validation error.
- Shared state components and navigation expose keyboard-accessible controls
  and semantic loading/error messages.
- No raw prompt, retrieved-document, or tool-argument bodies are shown by
  default.

The security tests do not claim OS isolation, multi-tenant authorization, or a
general secret/PII detector.

## Verification results

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS |
| `cargo test --locked --workspace` | 158 passed, 10 ignored, 0 failed; the ignored set includes eight explicit M4.6 fault tests and two worker-process tests. |
| Explicit Rust worker-process acceptance | 2 passed, 0 failed. |
| PostgreSQL console API tests | 3 passed, 0 failed. |
| PostgreSQL resilience integration tests | 6 passed, 0 failed. |
| `cargo build --locked --workspace --release` | PASS |
| `uv sync --locked --all-packages --all-extras` | PASS |
| `uv run ruff check .` / `uv run ruff format --check .` | PASS |
| `uv run mypy packages/python-sdk/src` | PASS, 95 source files. |
| `uv run pytest` with disposable PostgreSQL configured | 420 passed, 0 failed, 0 skipped (171.70 s). |
| Focused durable PostgreSQL E2E group | 12 passed, 0 failed. |
| Frontend typecheck / lint | PASS |
| Frontend Vitest | 45 passed across 14 files. |
| Frontend production build | PASS; JavaScript 374.21 kB raw / 109.91 kB gzip. |
| `uv audit --locked` | EXIT 1; see dependency status below. |
| Non-loopback proxy target build probe | PASS; build rejected the target with exit 1 and the credential-free loopback validation error. |
| `git diff --check` | PASS after documentation updates. |

The standalone Python run without test database URLs passed 406 tests and
skipped 14 database-gated cases. It is not the database acceptance result; the
420-test run above used the disposable PostgreSQL configuration.

## Dependency and release status

`uv audit --locked` on 2026-10-25 reported eight vulnerability records (the
four unique advisory IDs are repeated across the locked environments) and no
fix versions for `chromadb==1.5.9`:

- `PYSEC-2026-311`
- `PYSEC-2026-3813`
- `PYSEC-2026-3814`
- `PYSEC-2026-3815`

No risk acceptance or widened audit exception was made. Chroma-dependent
release configurations remain blocked. The console does not hide this blocker.

## Remaining limitations

- The current distributed path does not persist Recall@k, Precision@k,
  Hit Rate@k, MRR, or nDCG values. The dashboard presents diagnostic evidence
  and shows those values as not recorded.
- CPU/RSS, queue depth, global workflow rate, and production capacity figures
  are not exposed by coordinator APIs.
- Some workflow-start timestamps and diagnostic occurrence timestamps are not
  persisted separately; missing values remain unavailable.
- Worker lease expiry is not proof of process death. Trace completeness covers
  supported instrumentation only.
- The workflow API is bounded and the UI paginates; a production-scale
  synthetic browser-rendering benchmark was not run.
- Local API access relies on loopback and OS-user trust. There is no hosted
  authentication or tenant boundary.
- Hosted CI is unverified, Chroma release security remains blocked, and
  production readiness has not been assessed.
