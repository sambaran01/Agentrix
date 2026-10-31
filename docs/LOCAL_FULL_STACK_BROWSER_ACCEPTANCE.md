# Local Full-Stack Browser Acceptance

**Verdict: PARTIAL PASS**
**Run date:** 2026-10-31
**Tested commit:** `7ac2a9588674e21ddc80c6fdb33f9774dd6d93b5`
**Working tree:** pre-existing user/agent changes were present. This run changed the web package manifests, `web/vite.config.ts`, added the Playwright suite/configuration, and created ignored local test artifacts. No commit or push was made.

## Summary

The real Studio at `http://127.0.0.1:5173` was exercised in Microsoft Edge and through Playwright against the local coordinator, Studio API, workers, PostgreSQL, and Redis. The final browser suite passed **7/7 tests**. The latest browser-created two-step workflow was independently read back from PostgreSQL as `COMPLETED`; its Rust and Python steps each had a `SUCCEEDED` attempt. The dashboard showed all required local services healthy and 8/8 recent executions successful at the end of the run.

This is not full platform acceptance. No live inference ran. The Studio API's Groq live-call gate is disabled, and the existing shared token ledger had no safe remaining allowance under the stricter campaign budget. Authenticated approval decisions, tool dispatch, BGE ingestion/retrieval, strict replay of a real recording, and fault/restart/load tests remain unverified.

**Interaction result:** 24 reproducible control interactions passed; 0 failed; 7 broader journey groups remain blocked or untested (live LLM, approvals/tool chain, BGE pipeline, valid strict replay, failure/recovery, load/performance, and exhaustive responsive/accessibility/control coverage). The blocked/unverified groups are not counted as passed controls.

## Service health

All app services bind to loopback. PostgreSQL and Redis use task-owned containers and an isolated volume/database. The pre-existing Windows PostgreSQL on port 5432 was left untouched and was not used for this run.

| Service | Host / port | Version / state | Health evidence | Startup command or method |
| --- | --- | --- | --- | --- |
| Studio (Vite) | `127.0.0.1:5173` | Vite 8.3.5; running | Dashboard and every primary route loaded; proxied coordinator requests succeeded | `npm run dev -- --port 5173` |
| Coordinator | `127.0.0.1:8080` | Rust coordinator 0.1.0; running | `GET /health/ready` returned `{"status":"ready"}`; UI readiness was Healthy | `target\debug\agentrix-coordinator.exe` with the private isolated stack environment |
| Python Studio API | `127.0.0.1:8765` | Python 3.12; running | `GET /api/v1/health` returned ready, API v1, 17 scenarios, 6 agents, 7 providers | `.venv\Scripts\agentrix.exe studio serve --port 8765` |
| Rust worker | coordinator-managed; no inbound port | running | Registered ACTIVE; Rust `json.identity` attempt succeeded; heartbeat/lease refreshed | `target\debug\agentrix-worker.exe` with the private isolated stack environment |
| Python workers A/B | coordinator-managed; no inbound port | Python 3.12; running | Both registered ACTIVE; Python `python.agent.echo` attempt succeeded | `.venv\Scripts\agentrix.exe worker start --app agentrix.examples.observability_worker:build_observability_worker_a` and `..._b` |
| PostgreSQL + pgvector | `127.0.0.1:55439` | PostgreSQL 18.6; pgvector 0.8.7; container running | `SELECT 11` SQLx migrations; vector extension/version query; coordinator readiness; authoritative run/step/attempt reads | Task-owned container `agentrix-browser-pg-2026103166a66965`; `docker start agentrix-browser-pg-2026103166a66965` |
| Redis | `127.0.0.1:56379` | Redis 7.4.11; container running | `redis-cli ping` returned `PONG`; dashboard reported Redis Healthy | Task-owned container `agentrix-browser-redis-2026103166a66965`; `docker start agentrix-browser-redis-2026103166a66965` |
| BGE embedding runtime | none started | Not tested | This run did not invoke the local BGE/ONNX benchmark or ingest a corpus. Existing Campaign C retrieval evidence was left unchanged. | The repo's existing offline benchmark is `uv run python scripts/evaluate_campaign_c_retrieval.py`; it requires its separately configured isolated DSN and cached model. |

The isolated database, Redis data, and private environment files are under `target/local-full-stack-browser-acceptance/20261031-66a66965/`. Credential values are intentionally omitted here. The task-only duplicate Vite/API instances on ports 5174/8766 were stopped after testing; the canonical 5173/8765 services and the coordinator, workers, PostgreSQL, and Redis remain running.

## Browser interaction inventory

The reproducible Playwright inventory covers **24 distinct control interactions: 24 passed, 0 failed**. It also visits all 10 primary routes. The manual Edge exploration exercised additional dashboard, workflow-list, graph, and trace filters; those exploratory clicks are described below and are not double-counted in the 24 reproducible controls. Counts here describe the controls exercised, not every control discovered in the product.

| Page | Controls/actions tested | Result | Not covered / blocked |
| --- | --- | --- | --- |
| Overview | Date range, refresh, KPI/status navigation, sort/filter, chart details, health popover, command palette | Passed in manual Edge exploration; route included in browser smoke | Responsive/mobile layout, keyboard-only audit, long-run performance |
| Workflows / builder | Create link, empty submit validation, name/input editing, add step, handler selection, step JSON, dependency checkbox, valid submit, trace tab; manual list search/filter/sort/refresh and graph zoom/fit/node selection | Passed; workflow reached persisted `COMPLETED` state | Mid-flight cancellation, retry/timeout, duplicate submission races, coordinator/worker crash recovery; rerun is explicitly unavailable in this API |
| Simulation Lab | Scenario selection, registered fault configuration, baseline/fault comparison | Passed; baseline and `timeout_after_commit` comparison returned passing assertions and persisted local artifacts | Stop/cancel during a long run and regression-recipe export click |
| Traces / debugger | Trace search and status filter, open debugger, event filter, timeline zoom, panel width, telemetry disclosure, DAG node selection | Passed against persisted workflow evidence | Model/tool span behavior; the run contained deterministic local steps only |
| Replay | Invalid artifact file selection | Passed: invalid JSON was rejected and page states imported files stay local | Valid strict offline replay and missing-recording replay were not run; replay page is a local artifact viewer, not durable coordinator replay |
| Evaluations | Workbench view, RAG dataset JSON input, deterministic evaluation submit; persisted evidence view inspected | Passed; local API returned a visible deterministic metric artifact | BGE retrieval/generation, groundedness judge, Campaign C report workflow, model comparison |
| Models & Providers | Registry inspected; Groq connection check clicked from Studio | Metadata rendered. Connection check returned HTTP 409 `LIVE_CALLS_DISABLED`; UI showed a failure alert. The server correctly denied the check before calling the provider. | Groq one-token/live generation, provider switching/config mutation, usage/request-ID visibility |
| Workers | Refresh and Rust worker detail link | Passed; 3 active registrations matched dashboard and coordinator state | Worker loss, lease expiry, restart and recovery |
| Approvals / Policies | Invalid credential form and Unlock action | Passed fail-closed behavior; invalid token shape was rejected before a request | Valid credential unlock, pending approval creation, approve/reject/expiry/races and protected tool execution |
| Settings | Route and live coordinator readiness page | Passed; liveness/readiness displayed correctly | No settings mutation controls exercised |

The 5174 Studio origin was tested briefly and rejected with HTTP 403 by the configured Origin allowlist. Repeating the same safe simulation from the documented 5173 origin succeeded. This is expected Origin enforcement, not an application defect.

## End-to-end journeys verified

1. **Workflow journey:** Opened the Studio builder; confirmed empty submission validation; created a two-step DAG (`json.identity` followed by dependent `python.agent.echo`); observed completion; switched to the distributed-trace debugger. PostgreSQL showed the latest Playwright run, both steps `COMPLETED`, and succeeded attempts attributed to registered Rust and Python worker IDs.
2. **Simulation journey:** Selected the registered `refund-safe-001` scenario and ran baseline plus `timeout_after_commit` fault comparison. Both results passed their `max_tool_effects` and `final_state` assertions. These are local simulator effects, not external actions.
3. **Evaluation journey:** Submitted explicitly supplied ranked document IDs and relevance grades to the local Studio evaluation endpoint. The result appeared in the workbench with deterministic Recall@k/other supplied-evidence metrics. This does not measure retrieval quality from BGE or a live answer.
4. **Worker journey:** Refreshed the coordinator worker registry, opened a Rust registration, and confirmed Rust/Python workers were ACTIVE with current lease/heartbeat evidence.
5. **Security-negative journey:** Submitted an invalid-format operator credential. The UI rejected it and stayed locked; no approval operation was authorized.
6. **Provider gate journey:** Clicked Groq “Test connection” in Studio. The backend returned HTTP 409 with `LIVE_CALLS_DISABLED`; the UI displayed the failure. No Groq model-list request or inference proceeded.
7. **Replay input journey:** Selected malformed JSON and observed client-side artifact rejection. No upload or replay execution occurred.

## Live LLM verification

| Campaign requests | Model | Provider request IDs | Tokens | Result |
| ---: | --- | --- | --- | --- |
| 0 | `openai/gpt-oss-120b` | None | 0 input / 0 output / 0 reasoning; 0 reserved by this browser run | **BLOCKED.** Studio reported the server live-call gate disabled. The shared local Groq ledger was already at the stricter campaign budget boundary from existing evidence. No inference call was forced or attempted. |

No visible generated answer, live trace, provider usage, request ID, or token accounting was produced in this browser campaign. Provider-side independent usage verification is not applicable because no inference request was made. The HTTP 409 connection check was a local backend denial, not a provider request.

## Regression checks and artifacts

| Command | Result |
| --- | --- |
| `npm run test:e2e` | **PASS** — 7/7 real-stack Playwright tests, one worker, zero retries; the final run included the provider-gate assertion |
| `npm run test -- --run` | **PASS** — 32 Vitest files, 256 tests. An initial run exposed Playwright test discovery overlap; Vitest now excludes `e2e/**`. |
| `npm run typecheck` | **PASS** |
| `npm run lint` | **PASS** |
| `npm run build` | **PASS** — Vite production build |
| `cargo build --locked -p agentrix-coordinator -p agentrix-worker` | **PASS** — coordinator and worker binaries built for the running stack |
| Isolated PostgreSQL checks | **PASS** — 11 migrations, pgvector 0.8.7; latest workflow's two steps/attempts read back as completed/succeeded |
| `git diff --check` | **PASS** — line-ending warnings only |

Exact browser command: from `web`, set `TEMP` and `TMP` to `target/local-full-stack-browser-acceptance/tmp`, then run `npm run test:e2e`. Playwright uses installed Microsoft Edge (`channel: msedge`), a single worker, and zero retries. Live tests are tagged `@live-llm` and excluded from the default project; opt-in does not override server gates or shared quota.

Artifacts:

- Healthy dashboard screenshot: `target/local-full-stack-browser-acceptance/playwright/test-results/local-stack-implemented-St-a4bac-ainst-the-local-coordinator-local-stack/dashboard-healthy.png`
- Completed workflow screenshot: `target/local-full-stack-browser-acceptance/playwright/test-results/local-stack-creates-execut-6ac4d-endent-Rust-Python-workflow-local-stack/workflow-completed.png`
- Playwright HTML report: `target/local-full-stack-browser-acceptance/playwright/html-report/index.html`
- Suite source/config: `web/e2e/local-stack.spec.ts`, `web/playwright.config.ts`

The browser tests initially failed while Edge tried to write its profile under a sandbox-managed temp folder, and several first-pass test selectors were incorrect. Temporary browser files were redirected into the ignored repository artifact directory and selectors were corrected. Those were test harness issues; the final suite passed. The one application-observed 409 was the intentional provider gate response.

## Remaining blocked or not-tested paths

- Real Groq generation through Studio, including a visible response, model-request trace, usage/request ID, tool calls, streaming, timeout and cancellation.
- Provider model-list connection check; HTTP 409 gate enforcement was verified, so external metadata contact was not attempted.
- Provisioned operator authentication and durable approval queue/approve/reject/expiry flows. Approval authority was left unprovisioned in the isolated database.
- Production LLM tool-call to schema validation, authorization, M7 approval, durable effect, result and continuation chain.
- BGE document ingestion, embedding persistence, retrieval/citation, grounded generation and comparison against Campaign C ground truth. Existing benchmark evidence was preserved, not replaced.
- Valid recording/strict replay, replay of missing recordings, and network-denied replay.
- Redis/PostgreSQL interruption, coordinator/worker crash, lease-expiry recovery, cancellation and concurrent workloads.
- 10/25/50-workflow load, CPU/memory measurements, responsive layouts and a complete accessibility/keyboard audit.
- Every individual visible control was not exhaustively clicked. Disabled pagination/rerun controls and the remaining routes' secondary controls are not included in the 24-control reproducible count.

No production application defect was confirmed or changed in this run. The only code change outside the test suite was excluding Playwright specs from Vitest discovery. Product-level correctness, security, and persistence evidence above is local integration evidence only; unverified paths prevent a full PASS.
