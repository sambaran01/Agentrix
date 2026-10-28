# Full-system verification — 2026-10-28

This follow-up supersedes the earlier environment observations where indicated.
Verification uses GPT-6 Luna agents for frontend/framework acceptance and a GPT-6
Sol agent for independent performance/correctness review. Existing uncommitted
Bedrock/cache work is preserved; no commit, push, AWS request, or model download.

## Infrastructure

Outside the restricted sandbox, the existing PostgreSQL 18 service responds on
5432. It is left untouched. A separate cluster was initialized under
`target/fullstack-acceptance-pg-20261028` and bound to 127.0.0.1:55439. Its
task-owned databases use the required `agentrix_test_` prefix. Trust authentication
is limited to this disposable loopback cluster. Test processes own their schemas.

Docker CLI cannot reach its configured local engine; Docker Desktop executable
was not found at its standard location. Redis/redis-server/Memurai is unavailable.
pgvector's PostgreSQL extension control file is absent. Redis lifecycle and live
pgvector checks therefore remain blocked; installing Python clients does not prove
those services work.

## Verified results

- `cargo test --workspace --quiet` exited 0 against `agentrix_test_fullstack`.
  Repository-ignored Redis/stress profiles remain ignored. An initial invocation
  against the cluster's `postgres` database correctly failed its safety name guard;
  no guard was bypassed, and rerun used a separately created named test database.
- LangChain/LangGraph integration, worker and CLI acceptance: 75 passed in 13.65s.
- All safe locked extras installed, including provider SDKs, telemetry, vector
  clients, worker/durable, Studio and LangChain/LangGraph. Chroma/rag extras excluded.
- Full SDK mypy: passed, 120 source files.
- Frontend serial tests: 247 passed across 30 files.
- Full Python suite with safe extras and the disposable database: 1,007 passed,
  4 skipped, 9 live tests deselected in 274.83s. Real Python/coordinator/worker
  acceptance ran. Skips: Docker-owned PostgreSQL restart/security profiles,
  excluded Chroma, and live pgvector (no server extension).
- After the final catalog and Bedrock matching changes, 63 focused provider,
  recording/replay, Studio metadata and catalog tests passed. Full mypy still
  passed all 120 modules; Ruff check and format (289 files) passed.
- Real Studio and Vite services on 127.0.0.1:8765 and :5173 returned direct and
  proxied health readiness. A browser check reproduced a blank Providers page:
  API `invocation_apis: null` was dereferenced as an array. The frontend type and
  null guard were corrected; 23 focused provider tests passed and the real browser
  then rendered all six provider cards without triggering provider tests.
- Independent loopback HTTP verification returned 200 for coordinator
  `:8080/health/ready`, Studio `:8765/api/v1/health`, and both Vite proxy routes
  `:5173/api/health/ready` and `:5173/studio-api/api/v1/health`.
- A workflow submitted through Vite's `/api/v1/workflows` proxy completed in
  approximately 160 ms: `console-acceptance-20261028`, ID
  `6f205f99-3541-4e37-ac14-2ed1e3c82b46`. Browser Workflows showed one step and
  one attempt; Overview showed 1/1 success and healthy coordinator/PostgreSQL.
  Traces indexed the workflow, and the debugger displayed nine persisted entries.
  `json.identity` emitted no diagnostic spans; that absence remains visible.
- Browser Workers showed standalone Rust worker
  `d30f9e8c-48bb-489a-a42c-5b6c631a8f01` ACTIVE/Available, generation 1.
  The coordinator used separate database `agentrix_console_acceptance` on the
  task-owned cluster, with loopback service ports 8080, 8765 and 5173.
- Post-null-fix frontend typecheck, lint and production build passed. Full serial
  Vitest rerun: 248 passed across 30 files in 100.16s (`--maxWorkers=1`). The earlier
  247-test run competed with Python tests, so its timing is not a valid comparison.
  Browser reload emitted no new exception after the fix; its console retained the
  two earlier pre-fix exceptions in the existing buffer.

Python asyncio initialization requires loopback socketpair access on this Windows
host; real process tests run outside the restricted sandbox. Earlier sandbox hangs
are not treated as application defects or successful acceptance.

## Optimization

The fixed Studio scenario catalog now sorts its frozen list-item projection once
on construction and slices the stored tuple for pagination. Snapshot lifetime and
public page ordering are retained. Offline repeated 256-item pagination measured
80.027 us/call before versus 0.259 us/call after; this is a microbenchmark, not a
browser latency claim. Three new tests and 40 existing Studio API tests passed.

Independent review also found that Bedrock's family substring matching accepted
lookalike custom model IDs. Matching now normalizes recognized bare IDs, regional
inference-profile IDs and Bedrock model ARNs, then checks anchored family prefixes.
Unrecognized custom IDs require an explicit descriptor. A regression failed before
the fix; 60 focused provider/replay/Studio tests passed after it. No AWS call was
used to verify this contract.

Recording parse reuse remains deferred: measured repeated parsing is significant,
but sharing unredacted parsed values across validation/redaction deserves separate
bounded lifetime and security review. No global sensitive-payload cache was added.

## Dependency security

Online `uv audit --locked` completed and returned eight advisory entries for
`chromadb==1.5.9`, representing four distinct CVEs: CVE-2026-45829, CVE-2026-45830,
CVE-2026-45831 and CVE-2026-45833. The audit reported no fixed versions. Chroma is
not installed or enabled in the acceptance environment; the optional lockfile
entries and release security blocker remain visible.

Online `npm audit --json` returned zero vulnerabilities across 303 dependencies.

## Reproduction

Use the task-owned database only; do not point destructive integration tests at a
developer or production database:

```powershell
$env:AGENTRIX_TEST_DATABASE_URL = "postgres://agentrix_acceptance@127.0.0.1:55439/agentrix_test_fullstack"
cargo test --workspace --quiet
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL = "postgres://agentrix_acceptance@127.0.0.1:55439/agentrix_test_python_e2e"
.\.venv\Scripts\pytest.exe -q -ra
.\.venv\Scripts\mypy.exe packages/python-sdk/src
```

These URLs work only while this session's isolated cluster is running. The existing
`scripts/run_m8_local_acceptance.ps1` remains the reproducible disposable Docker
runner when a local Docker engine and cached/available images are present.

## Cleanup and remaining limits

Owned Studio, Vite, coordinator and standalone worker processes were stopped.
`pg_ctl` stopped only the explicitly identified task-owned cluster; port 55439
then returned no response while the unrelated existing 5432 service still accepted
connections. Generated cluster files remain under ignored `target/` for inspection.

Redis lifecycle, Docker-managed database restart, live pgvector extension behavior,
and paid/live-provider acceptance remain unverified. No M7 policy/approval source
semantics were changed. Hosted CI was not run. Readiness and one supported workflow
do not establish production load capacity or acceptance of every dashboard action.
