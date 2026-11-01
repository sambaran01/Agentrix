# M11.2 Durable Replay and Recovery Acceptance

**Verdict: PARTIAL PASS.** Coordinator replay/recovery code and isolated PostgreSQL integration coverage are implemented and passing. The live browser stack still runs an older coordinator binary, so strict replay and recovery could not complete through the live coordinator. No independent provider-counter replay proof, crash fault-injection campaign, Redis wakeup test, pgvector verification, or performance benchmark was completed.

## Tested revision and preservation

- Repository: `C:\Users\Lenovo\Desktop\Agentrix`; branch `main`.
- Base revision: `80dafed5301e34b0285c7c99e2d06d001ad40749` (`feat(runtime): checkpoint secure M11.1 BYOK execution`). No remote fetch was performed.
- The local checkpoint is ahead of `origin/main` by one commit; no push was performed.
- M11.2 changes are in the working tree and have not yet been committed.
- Existing M11.1 execution `ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b` and its evidence were preserved. No application database was reset and no provider/credential data was deleted.
- No paid inference or AWS calls were made. The M11.2 browser attempt stopped at a coordinator 404 before replay or inference dispatch.

## Implementation completed

### Strict replay

- Added migration `0017_strict_replay.sql` for owner-bound replay records, a versioned JSONB manifest, SHA-256 integrity metadata, and an immutable-record trigger.
- Added a transactional repository path that accepts only completed, owner-bound runs with completed outputs. LLM nodes require a matching successful inference record, sanitized result, provider, and model.
- Replay copies the original workflow and step outputs into a new completed run, remaps step IDs and dependency references, records replay events, and does not enqueue workers, resolve credentials, or create inference attempts.
- Replay reads verify record ownership, manifest digest, replay status, workflow input/output, and persisted step output against the manifest. Missing/incomplete/unauthorized sources fail closed.
- Added authenticated coordinator `POST/GET /v1/workflows/{id}/replay` routes. The public response contains the replay ID, original ID, hash, and workflow summary; it does not expose the full recording manifest.

### Ambiguous inference recovery

- Added migration `0018_inference_recovery.sql` with an optimistic version column.
- Added owner-scoped listing/detail and audited recovery actions: `acknowledge_unknown`, `confirm_failed_no_effect`, and `authorize_retry`.
- Recovery decisions use a row lock and expected-version check. Retry authorization requires the workflow and step to be `NEEDS_ATTENTION`, with no active attempt or lease. It leaves the original inference attempt intact, requeues the step, adds a workflow event, and signals Redis if configured.
- A reason is mandatory; a no-effect confirmation requires a bounded evidence reference. Responses expose sanitized provider/model/request/error metadata and audit history only.
- Added a focused recovery panel to workflow details. It distinguishes an unavailable API from an empty queue, shows dispatch uncertainty and audit history, and requires an explicit confirmation before authorizing another provider request.

## Verification results

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | PASS |
| `git diff --check` | PASS |
| `cargo check --target-dir target -p agentrix-coordinator --test postgres_integration` | PASS |
| `cargo test --target-dir target -p agentrix-coordinator --lib` | PASS — 58 passed, 0 failed |
| `cargo clippy --target-dir target -p agentrix-coordinator --all-targets -- -D warnings` | PASS |
| Coordinator PostgreSQL integration suite | PASS — 35 passed, 0 failed, isolated schema per test |
| `npm test -- --run --testTimeout=20000` | PASS — 280 passed across 34 files |
| `npm run typecheck` | PASS |
| `npm run lint` | PASS |
| `npm run build` | PASS |

PostgreSQL test target identity was verified as `agentrix_test_app` / `agentrix_test_admin`, PostgreSQL 18.6 at `127.0.0.1:55432`. The harness enforces the `agentrix_test[_suffix]` database-name prefix and creates isolated per-test schemas. The application database on port 5432 was not used by this test run.

The two relevant database tests are:

- `strict_replay_restores_completed_owner_bound_outputs_and_rejects_incomplete_runs`: passed. It includes an LLM inference recording, verifies the recorded model output is restored, asserts zero replay inference-attempt rows, rejects output tampering, and rejects an incomplete owner-bound source.
- `ambiguous_inference_recovery_is_owner_scoped_versioned_and_audited`: passed. It verifies unauthenticated denial, owner scoping, stale-version conflict, explicit retry authorization, preserved original `OUTCOME_UNKNOWN` history, durable audit records, and dispatch uncertainty after confirming no effect.

The live coordinator executable was locked by PID 19588 at `target/debug/agentrix-coordinator.exe`. To avoid replacing it, the PostgreSQL integration binary was built under a temporary distinct Cargo binary name; the manifest and test source were restored in a `finally` block. The complete PostgreSQL suite was then run from the resulting test binary:

```powershell
$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_app'
& .\target\debug\deps\postgres_integration-ec17812200fb535b.exe --test-threads=1
# 35 passed, 0 failed
```

The exact executable name is build-output-specific. The build also used `CARGO_INCREMENTAL=0`, `CARGO_BUILD_JOBS=1`, and `AWS_LC_SYS_NO_ASM=1`. The shared-target direct Cargo test initially failed because Windows denied replacing the executable in use. The isolated target's first `aws-lc-sys` native build stalled without compiler output and was canceled; no source or live service was removed.

## Browser and current service state

The actual Studio page was opened at:

`http://127.0.0.1:5173/workflows/ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b`

The persisted M11.1 output and four completed steps remained visible. Clicking **Strict replay (recorded outputs)** reached the running coordinator, which returned 404 for the new replay route. Studio displayed: “Strict replay was rejected. The coordinator requires a complete, authorized recording.” Recovery displayed “Recovery status is unavailable from the coordinator.” The previous false empty-queue message is fixed. This is a real browser failure, not a passing replay journey.

Current read-only health probes:

| Service | Address | Result |
|---|---|---|
| Studio | `http://127.0.0.1:5173` | HTTP 200 |
| Studio API | `http://127.0.0.1:8765/api/v1/health` | HTTP 200, ready; 17 scenarios, 6 agents, 7 providers |
| Coordinator | `http://127.0.0.1:8080/health/live` | HTTP 200 |
| Coordinator readiness | `http://127.0.0.1:8080/health/ready` | HTTP 200 |
| Coordinator console health | `http://127.0.0.1:8080/v1/console/health` | Degraded |
| PostgreSQL | Coordinator health | Healthy |
| Python worker | Coordinator health | 1/1 healthy |
| Rust workers | Coordinator health | No registrations |
| Redis | Coordinator health | Not configured; PostgreSQL polling fallback active |
| pgvector | Test DB capability check | Extension unavailable and not installed (`false/false`) |

The coordinator process started on October 31 at 22:02 local time. Its two new routes returned 404, while route tests built from current source pass, confirming the live executable is older than the tested source. Docker Desktop is unavailable and no Redis server/client binary is installed; the native PostgreSQL 18.6 instance does not provide pgvector. No container, volume, application schema, or database data was changed to address those infrastructure gaps.

The browser screenshot from the current replay attempt was captured in the browser session. The prior successful BYOK execution screenshots remain at:

- `target/m11-final-acceptance-private/evidence/m11-byok-completed.png`
- `target/m11-final-acceptance-private/evidence/m11-byok-validated.png`

The prior completion screenshot is from M11.1 and is evidence only for the original run, not replay.

## Completion matrix

| Gate | Result | Evidence / limitation |
|---|---|---|
| Coordinator strict replay API and persistence | **VERIFIED LOCAL INTEGRATION** | Current-source route/DB test passed; replay output integrity check passed. |
| Replay of the preserved BYOK run | **BLOCKED** | Live coordinator returns 404. No replay execution ID exists. |
| Replay zero inference attempts | **VERIFIED LOCAL INTEGRATION** | PostgreSQL test asserts no replay inference rows. |
| Independent provider request counter for replay | **NOT VERIFIED** | No active instrumented provider counter was sampled around a completed live coordinator replay. |
| Ambiguous attempt recovery API | **VERIFIED LOCAL INTEGRATION** | Owner, auth, version, no-effect evidence, retry authorization, and audit checks pass. |
| Fault-injection no-duplicate proof | **NOT TESTED** | No worker/provider crash matrix or independently persisted request-counter experiment was executed. |
| Recovery UI | **PARTIAL** | UI control and test coverage pass; live recovery data/actions are blocked by outdated coordinator. |
| Redis wake/reconnect/fallback | **PARTIAL / BLOCKED** | Health confirms fallback; Redis unavailable, so publish/consume/reconnect were not tested. |
| pgvector | **BLOCKED** | Extension unavailable; no extension/image install attempted because Docker is unavailable and the active PostgreSQL installation lacks the module. |
| Performance benchmarks | **NOT TESTED** | No 30-run or concurrency benchmark; no latency/throughput values claimed. |
| Frontend browser journey | **PARTIAL** | Actual persisted workflow opened; replay action visibly failed on the old backend. No end-to-end replay or operator recovery passed. |

## Remaining work to reach PASS

1. Perform a controlled coordinator restart from the original configuration using the rebuilt current-source binary, apply migrations 0017/0018 to the intended application database after verifying the exact connection target, and confirm the 8080 service reports the current route behavior.
2. Replay `ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b` through Studio; record the replay ID, persisted PostgreSQL rows, identical output, and before/after independent local-provider request counter.
3. Run worker crash/timeout/cancellation fault injection at the dispatch reservation/network/response-persist boundaries. Assert the independent loopback request counter never increments automatically after an ambiguous outcome; then exercise the operator recovery UI and verify audit persistence.
4. Restore a local Redis service and test notification plus PostgreSQL polling fallback across disconnect/reconnect and coordinator restart.
5. Install pgvector through a supported PostgreSQL 18-compatible method with backup and rollback, then verify vector column/similarity queries without replacing the active data directory.
6. Run at least 30 deterministic workflows at supported concurrency levels and report measured percentiles and resource use.

## Final verdict

**PARTIAL PASS.** The source implementation, database migrations, owner-bound strict replay behavior, recovery transaction, and UI error handling have regression coverage. The critical M11.2 acceptance proof is incomplete: the actual coordinator currently serving the browser is stale, no real replay ID exists, no independently observed zero-call replay counter exists, no crash-injection duplicate-dispatch proof exists, Redis/pgvector are unavailable, and benchmarks are not measured. M11.2 is not accepted.

## Runtime activation addendum — 2026-11-01

The stale-process blocker above was resolved during this acceptance run. The original wording records the initial observation; the evidence below supersedes its coordinator and replay status.

### Git and source activation

- Branch is `main`, with the pre-existing local checkpoint `80dafed5301e34b0285c7c99e2d06d001ad40749` one commit ahead of `origin/main`.
- No active Git process or pre-existing `.git/index.lock` was present. The `.git` ACL grants the local user full control, and `.git/index` is not read-only. Creating the lock failed because the execution environment marks `.git` read-only; this is a sandbox boundary rather than an NTFS ACL or stale-lock problem. No lock was removed. After final staged-content and secret-pattern review, local checkpoint `5750b7f` (`feat(reliability): add strict replay and recovery acceptance`) was created with the approved Git write boundary. No push was attempted.
- Coordinator source at build time was the current worktree based on `80dafed`, including the uncommitted M11.2 changes. `scripts/cargo_acceptance.ps1 build -- -p agentrix-coordinator` succeeded with `CARGO_INCREMENTAL=0`, `CARGO_BUILD_JOBS=1`, and `AWS_LC_SYS_NO_ASM=1`.
- The rebuilt `target/debug/agentrix-coordinator.exe` now owns port 8080 (PID 6352). `/health/ready` returned 200. Unauthenticated replay and recovery requests returned 401, confirming route registration and authentication enforcement. Authenticated replay creation returned 201 and replay retrieval returned 200. This corrects the prior stale-coordinator 404 observation.

### Strict replay evidence

- Original execution: `ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b`.
- Replay execution: `9a7811e4-892b-475d-8bdc-3f6c564611ce`.
- The original run had four completed steps, with its final value stored in the terminal `python.agentrix.workflow_output` step; the legacy run-level output column is NULL. Replay was fixed to derive the eligible result from that final output step, while failing closed for other incomplete executions. A PostgreSQL regression test first reproduced the rejection, then passed after the fix.
- Read-only PostgreSQL verification in isolated schema `m11_final_acceptance_20261031_2202` found four completed replay steps with outputs, a replay manifest linked to the original with a 32-byte SHA-256 digest, same persisted owner, and zero inference-attempt rows for replay. Original and replay final values matched: `Agentrix coordinates and observes AI workflow execution.`
- The Playwright journey passed (1 test): it unlocked Studio, opened the original, invoked strict replay, opened the resulting replay, checked output and completion, refreshed, checked persistence, and sampled the local provider counter. Counter artifact value was 3 before and after. Screenshot: `target/m11-final-acceptance-private/evidence/m112-replay-completed.png`.
- Limitation: the provider fixture process was not running during replay, and the counter is its independently persisted local artifact rather than an upstream provider log or a live socket-observing counter. Database evidence also shows no replay inference attempt. No paid provider call occurred. Playwright trace recording was disabled so the operator session credential could not be serialized into trace artifacts.

### Current verification

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | Passed |
| Coordinator library tests | 58 passed, 0 failed |
| PostgreSQL integration tests | 35 passed, 0 failed against isolated `agentrix_test_m11` on port 55432 |
| `cargo clippy --all-targets -- -D warnings` | Passed |
| Studio Playwright strict replay | 1 passed |
| Frontend Vitest | 280 passed across 34 files |
| Frontend typecheck | Passed |
| Frontend ESLint | Passed |
| Frontend production build | Passed |
| `git diff --check` | Passed before this report update; rerun before checkpoint |
| Python pytest | Passed in approved local execution context with paid/live provider opt-ins set to `0`: **1,252 passed, 16 skipped, 9 deselected**. Command: `python -m pytest -q -o faulthandler_timeout=60 --basetemp=target/pytest-m112-full`. An earlier restricted-runner attempt stalled in Windows asyncio socket-pair setup; the isolated test and full suite passed after switching execution context. `ruff check .` and `mypy packages/python-sdk/src` passed. |

### Services and remaining gates

- Studio `127.0.0.1:5173`, Studio API `127.0.0.1:8765`, rebuilt coordinator `127.0.0.1:8080`, and isolated PostgreSQL `127.0.0.1:55432` are running. The Studio API health endpoint returned ready. The Python worker was intentionally not started during replay acceptance to ensure no live inference could be dispatched.
- Redis remains unavailable: Docker CLI exists but no Docker engine is reachable, and no local Redis/Valkey service is installed. PostgreSQL polling fallback remains available; Redis publish/consume/reconnect was not tested.
- pgvector remains unavailable: PostgreSQL 18.6 lacks the installed extension control/module and no compatible extension is available locally. No image or database volume was replaced.
- Final process recheck found the previously used local services had exited. PostgreSQL PID 6788 was verified from its command line as belonging to the isolated test data directory, then stopped cleanly. Restart was attempted, but the process could not bind `127.0.0.1` (`Permission denied` for both IPv4 and IPv6) in the current execution environment. A follow-up found no listeners on ports 5173, 8080, 8765, 5432, 55432, or 6379; C: had 86.78 GB free and the Docker engine remained unavailable. No services are claimed running at handoff; startup requires a local execution environment that permits loopback binding.
- No deterministic crash-injection campaign or operator recovery browser action was run. No 30-run benchmark was run. These remain unverified; the successful restore-only replay does not establish those guarantees.
- The checked-in source changes include coordinator replay/recovery routes and persistence, migrations 0017/0018, Studio recovery/replay UI, the terminal-step-output compatibility fix and regression case, and the Playwright replay journey.

### Updated verdict

**PARTIAL PASS.** The current coordinator is activated and authenticated strict replay is verified end-to-end in Studio and PostgreSQL with an unchanged local counter artifact. M11.2 is not accepted because the independent live provider counter proof is limited, crash-injection/no-duplicate-dispatch and operator recovery acceptance remain unrun, Redis and pgvector are unavailable, and performance benchmarks are missing. No paid inference was performed.
