# M10 Campaign B — Studio/API performance audit

This is a bounded, local browser/API observation. It does not establish a
general capacity or production performance guarantee. The probe uses the
already-running Vite/coordinator stack, an isolated Edge context, loopback
requests only, and no provider calls. It does not start services, create
workflows, or mutate coordinator state.

## Probe

`benchmarks/performance/studio_probe.cjs` navigates to one supplied Studio
route, waits for the page to render, then counts coordinator API responses for
5–60 seconds. It reports DOM-ready and route-render times, browser-observed API
latency percentiles, response bytes, status counts, request rate and per-path
counts. These API latencies include browser, Vite proxy, coordinator, and
response transfer time; the root runner's direct API measurements are the
source for server-side endpoint timings.

The script requires `AGENTRIX_PLAYWRIGHT_CORE`, `AGENTRIX_M10_BROWSER_PATH`,
`AGENTRIX_M10_STUDIO_BASE_URL`, and either `AGENTRIX_M10B_WORKFLOW_ID` or
`AGENTRIX_M10B_STUDIO_PATH`. The default route is
`/workflows/{workflow_id}?tab=graph`. `AGENTRIX_M10B_DURATION_SECONDS` defaults
to 15. It requests Chromium sandboxing and aborts non-loopback browser
requests. Example, after the parent starts the owned services:

```powershell
$env:AGENTRIX_PLAYWRIGHT_CORE = 'C:\Users\Lenovo\Desktop\Glassbox\frontend\node_modules\playwright-core'
$env:AGENTRIX_M10_BROWSER_PATH = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$env:AGENTRIX_M10_STUDIO_BASE_URL = 'http://127.0.0.1:5173'
$env:AGENTRIX_M10B_WORKFLOW_ID = '<parent-supplied-workflow-id>'
$env:AGENTRIX_M10B_DURATION_SECONDS = '15'
node benchmarks/performance/studio_probe.cjs
```

## Static request and response-bound audit

- The workflow explorer requests 50 rows. It polls every 5 seconds only while
  its returned page contains an active workflow.
- Workflow detail polls the workflow and list-item endpoints every 5 seconds
  while the workflow is active.
- The graph view fetches all nodes from `GET /v1/workflows/{id}/graph`. This
  endpoint is not paginated, but workflow creation and persistence both enforce
  a 256-step maximum, so its response is bounded by the accepted workflow
  contract. React also displays at most 256 nodes.
- The active graph debugger polls step statuses, timeline, trace, and selected
  step attempts every 5 seconds. Step status fetching is capped at 256 rows in
  pages of 100 (up to three requests); timeline, trace, and attempts each
  request at most 100 rows. Workflow and list-item endpoints each poll every
  5 seconds; graph nodes load once. Thus an active graph page can issue up to
  eight API requests per 5-second polling interval after initial loading (two
  detail reads, up to three step pages, and timeline, trace, and attempts).
  The exact request count depends on workflow graph size and returned page
  lengths. This is bounded, intended behavior; the measurement will determine
  whether it creates a material cost for one browser and a large workflow.
- The coordinator's common persistence page validator allows `limit` 1–100
  and `offset` up to 1,000,000. This does not itself bound the graph endpoint,
  which is not paginated.

No production change is proposed by this static audit. Any polling or graph
contract change must be coordinated and justified by the measured result.

## Measurement status

| Measurement | Status | Evidence |
| --- | --- | --- |
| Browser route and API request rate against parent-owned large workflow | NOT RUN | Awaiting parent-provided running-service window and workflow ID. |
| Browser-facing API p50/p95/p99 and response bytes | NOT RUN | Probe prepared; no timings are invented. |
| Direct coordinator API p50/p95/p99 | Parent-owned | To be recorded with the root runner's endpoint timings. |
| Candidate bottleneck | UNCONFIRMED | Active graph view can issue up to 8 API calls per 5 seconds; needs measured browser and direct-API evidence before optimization. |

Report exact service ports, workflow shape, browser request counts, latency
percentiles, bytes, failures and any measurement limits here after the bounded
run. A single local run is observational evidence, not a capacity guarantee.

## Frontend regression checks (2026-10-29)

After the performance measurements closed, the requested frontend checks ran
from `web/`. `npm run typecheck`, `npm run lint`, and `npm run build` exited 0.
The build produced 1,114,981 bytes across 28 files under `web/dist/`, including
the bundled third-party notices.

The first `npm test -- --run` invocation exited 1 after 159.63 seconds:
31 test files (22 passed, 9 failed), with 222 tests passed and 27 failed out of
249. Failures included configured 5-second test timeouts and UI assertions
against missing or still-loading content. This run overlapped severe host
resource pressure while the Python full suite was stalled, so it is not enough
to attribute these failures to a frontend regression. After the serialized
Python rerun and database pause measurement completed, the single-worker
Vitest rerun passed all 31 files and 249 tests in 82.44 seconds with exit 0.
The initial timeouts are consistent with host contention and did not reproduce
under the serialized run. No frontend source changes were made.

The machine-readable check summary and per-check logs are in
`target/benchmark-results/m10b/regression/frontend/`. The Vitest summary is
transcribed from the completed command result because the first run's full
stream was not durably captured. The successful single-worker rerun has full
stdout/stderr logs. The report records both runs and the first-run capture
limitation explicitly.
