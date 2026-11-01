# M11.3 Infrastructure, Observability & Performance Acceptance

**Verdict: PARTIAL PASS.** PostgreSQL-backed recovery visibility and Studio polling improvements are implemented and tested. The existing live stack is healthy for PostgreSQL and the Python worker, and the saved recovery execution passed a real-browser recheck without changing the loopback provider counter. Redis, pgvector installation, activation of the newly built coordinator, full performance benchmarks, and the complete operational journey remain unverified or blocked.

## Scope and preservation

- Branch `main`; local history remains 12 commits ahead of `origin/main`; no push was performed.
- A reviewed local implementation checkpoint was created as `9ec84e0` (`feat(ops): surface authorized retry attempt progress`). The acceptance-report commit follows separately.
- The pre-existing M11.2.1 commits and M11.2.2 acceptance data were preserved. The application and isolated PostgreSQL clusters were not reset.
- No paid provider calls were made. The browser check reused completed run `662949a8-dafd-4ecf-92e1-ece7f9b93e1a` and did not submit a new inference.
- Two independently validated local commits from the preceding checkpoint work remain in history: `253e889` and `4800652`.

## Changes in this acceptance pass

- Recovery API rows now include the most recent operator-authorized replacement inference attempt, if consumed for that ambiguous attempt. The lookup is constrained by workflow, step, owner, and provider, and returns only sanitized attempt identifiers, status, request ID, error code, and update time.
- Workflow details refresh ambiguous-attempt state every five seconds while the run is active. The recovery panel displays the replacement attempt's current persisted state and timestamp, while keeping the original attempt marked unknown.
- Added PostgreSQL regression assertions for the replacement attempt identity, `SUCCEEDED` status, request ID, and update timestamp; added a frontend assertion for the pending replacement state.
- Updated the existing recovery browser assertion to match the new user-facing copy.

These changes deliberately do not shorten or release an inference-admission lease. A replacement attempt may remain `DISPATCH_RESERVED` while the limiter safely retains a concurrency slot after worker loss.

## Runtime diagnosis and service status

Host checks were run with access to the native local services after an initial restricted-shell probe falsely appeared to show closed ports.

| Component | Observed result |
|---|---|
| Studio `127.0.0.1:5173` | HTTP 200 |
| Studio API `127.0.0.1:8765/api/v1/health` | HTTP 200 |
| Coordinator `127.0.0.1:8080/health/live` and `/health/ready` | HTTP 200; `live` / `ready` |
| PostgreSQL isolated cluster `127.0.0.1:55432` | `pg_isready`: accepting connections; PostgreSQL 18.6 |
| Python worker | 1 healthy of 1 registered; worker `13720560-4485-4ed7-a96d-f8f87b134c19`, generation 12 |
| Rust worker | No registrations recorded |
| Redis | Not configured; PostgreSQL polling remains active |
| pgvector | Extension unavailable in the PostgreSQL installation |
| Docker | Docker Desktop engine unavailable in the prior host audit; no Redis server was available |

The coordinator listener is PID 15720, executable `target/m11_2-acceptance/debug/agentrix-coordinator.exe`, started 2026-11-01 17:30:25. It is the existing M11.2.2 build, not a binary containing this pass's API fields. The live `/v1/inference-attempts/ambiguous` response was inspected by field names only and lacks `replacement_attempt_status`.

The updated coordinator source compiled successfully to the separate, non-serving path `target/m11_3-acceptance/debug/agentrix-coordinator.exe` using Cargo's test profile. It was not activated because the original process's full environment could not be recovered. The active coordinator and worker were left running.

I did not stop or replace this process: the process launch environment and complete original database, vault, and worker configuration were unavailable to this shell. The private local runtime file contains operator/worker/vault test material but does not contain the database connection or the complete coordinator launch configuration. Reconstructing these values would risk starting against a different database or disconnecting the authenticated worker.

## Recovery-delay root cause

The M11.2.2 run timeline showed the replacement inference persisted as `DISPATCH_RESERVED` at 17:56:32.272 and transitioned to `DISPATCHED` at 18:00:32.362, then succeeded at 18:00:32.638. The managed provider limiter allows one concurrent Groq OSS request and uses a 300-second admission lease. The worker had crashed after a reserved admission slot; that conservative slot delayed the authorized replacement. Studio already polls active workflow state every five seconds, so the primary issue was a non-visible current inference state, not a missing terminal workflow poll. The new recovery list polling and replacement-attempt display address that observability gap without relaxing dispatch admission.

The live coordinator predates the new fields, so this UI state is verified in component tests and PostgreSQL, but not yet end-to-end against an activated binary.

## PostgreSQL and pgvector

- Isolated test database: `agentrix_test_m11` on PostgreSQL 18.6 at `127.0.0.1:55432`; distinct from application data.
- Focused test and full integration suite executed against that isolated database; results below.
- pgvector v0.8.7 source was built using the installed Visual Studio 2022 C++ toolchain and PostgreSQL 18 headers. Before installation, custom-format dumps were created for `agentrix_test_m11` and `agentrix_test_app`; `pg_restore --list` verified both backups.
- Installing `vector.dll` was denied when copying into `C:\Program Files\PostgreSQL\18\lib`. No ACL changes, database extension creation, schema change, or data replacement was attempted. The remaining action requires an administrator to run the official Windows `nmake install` step for the already built extension, then enable and test it only in an authorized target database.
- Vector storage, index, and similarity queries were therefore **not** verified.

## Redis

The coordinator's authenticated health response reports `redis: not_configured`; PostgreSQL polling fallback is active. No local Redis server or reachable Docker engine was available in the checked environment. Existing Rust tests cover bounded Redis health probing and non-blocking fallback when Redis is unavailable, but live publish/consume, disconnect/reconnect, and restart behavior were not exercised. PostgreSQL remains authoritative.

## Browser and provider evidence

Command run from `web` against the actual Studio and coordinator:

```powershell
node node_modules/playwright/cli.js test e2e/m1122-recovery-finalization.spec.ts --project=local-stack --workers=1 --reporter=line
```

Result: **1 passed** in 5.3 seconds. It authenticated the local operator, inspected the persisted ambiguous attempt and recovery audit, reloaded the completed execution, and verified the output. The independent fixture counter remained **2 → 2** and its access log did not change. This validates the preserved recovery journey, not the new replacement-status API field, because the serving coordinator is stale relative to this source change.

Existing screenshots remain available under ignored local evidence at `target/m11-final-acceptance-private/m1122-final-evidence/`. No screenshot from this pass is represented as proof of the new backend field.

## Verification

| Check | Result |
|---|---|
| Focused PostgreSQL recovery regression | **1 passed** |
| Full PostgreSQL integration suite | **35 passed, 0 failed** |
| Coordinator unit tests | **58 passed, 0 failed** |
| Focused workflow-detail frontend tests | **21 passed, 0 failed** |
| Full frontend tests | **282 passed, 0 failed** |
| Frontend typecheck | **Passed** |
| Frontend lint | **Passed** |
| Frontend production build | **Passed** |
| Rust format check | **Passed** |
| Rust Clippy | **Passed** on the established `target/m11_2-acceptance` cache with `CARGO_BUILD_JOBS=1`, `CARGO_INCREMENTAL=0`, and `AWS_LC_SYS_NO_ASM=1`; the first fresh-target attempt failed in the `aws-lc-sys` CMake build because generated Windows assembly source files were absent under the no-assembly configuration |
| Full Python pytest | **1,259 passed, 16 skipped, 9 deselected**; run with native loopback access and a bounded faulthandler exit |
| Ruff / mypy | Not rerun; this pass changes no Python source |
| Persisted recovery browser recheck | **1 passed**; counter stayed 2 → 2. It verifies the preserved M11.2.2 journey against the live stack, not the new replacement-status payload |
| Full new-state browser test | **Not verified**; active coordinator binary predates the API change |
| Redis live resilience | Not run; Redis unavailable |
| pgvector operations | Not run; extension install denied by Program Files ACL |
| 30-run benchmarks at concurrency 1/5/10 | Not run; only one worker was registered, and Redis is unavailable |

Commands executed for Rust and frontend checks:

```powershell
cargo fmt --all -- --check
$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_m11'
$env:CARGO_INCREMENTAL='0'; $env:AWS_LC_SYS_NO_ASM='1'
cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --test postgres_integration ambiguous_inference_recovery_is_owner_scoped_versioned_and_audited -- --exact --nocapture
cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --test postgres_integration -- --test-threads=1
cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --lib
cargo clippy --target-dir target/m11_2-acceptance -p agentrix-coordinator --all-targets -- -D warnings
.\.venv\Scripts\python.exe -m pytest -q -o faulthandler_timeout=180 -o faulthandler_exit_on_timeout=true --basetemp=target/m11-final-acceptance-private/pytest-m113-host
npm test -- --run src/features/workflows/workflow-detail-page.test.tsx
npm test -- --run
npm run typecheck
npm run lint
npm run build
node node_modules/playwright/cli.js test e2e/m1122-recovery-finalization.spec.ts --project=local-stack --workers=1 --reporter=line
```

The fresh `target/m11_3-acceptance` Clippy invocation failed during a clean `aws-lc-sys` CMake build; the exact same Clippy check then passed using the already-working acceptance target and serialized build jobs. The Python suite initially stalled in Windows asyncio's Proactor self-pipe creation when loopback was restricted; the same full suite passed with authorized native loopback access.

The database URL shown contains no password and targets only the isolated test database. The integration harness creates temporary schemas within it. The application database was not the test target.

Git review found no running Git process and no `index.lock`; the Windows ACL grants the current user full control. The initial stage failure came from this session's read-only `.git` boundary, not a stale Git lock or repository ACL. The exact reviewed files were staged and committed with the approved elevated write after a staged-diff credential scan reported no credential-like values.

## Remaining work and verdict

M11.3 is **PARTIAL PASS**. The tested recovery-status path is implemented, and the previous M11.2.2 security/recovery proof remains valid. Completion is blocked on:

1. Finish Clippy and the bounded Python suite, then record their actual summaries.
2. Activate the newly built coordinator using its original trusted launch configuration; verify the new recovery fields with an authenticated live API call and browser run.
3. Provide an authorized administrator session for the pgvector install step; then test vector operations without changing the active database or replacing data.
4. Provide a local Redis service/engine and verify live wakeups, polling fallback, disconnect, reconnect, and restart.
5. Run measured 30+ workflow benchmarks at supported concurrency levels after the runtime is activated; one registered worker does not support a valid concurrency 5/10 comparison.
6. Add and verify a service lifecycle script only after the trusted coordinator/worker configuration sources are available; this pass did not invent new start/stop settings.

No benchmark values or live infrastructure capabilities are claimed without observation.
