# M11.3.1 Deployment, Infrastructure & Performance Acceptance

**Assessment:** 2026-11-01
**Verdict: PARTIAL PASS**

The isolated PostgreSQL test database now has pgvector 0.8.7 enabled and its repository integration test passes. PostgreSQL integration, coordinator unit, Python, and frontend test suites pass. The serving coordinator was left running because its trusted launch environment cannot be recovered from available local configuration. Redis, the live M11.3 replacement-attempt status, and the requested 1/5/10-concurrency benchmark campaign remain unverified.

## Repository and host state

- Branch `main`, upstream `origin/main`; initial worktree was clean and 14 commits ahead.
- `git fetch origin` completed; remote had not advanced (`origin/main...main` = `0 14`).
- C: had approximately 87.4 GB free during the audit.
- Existing local services remained running. PostgreSQL 18.6 at `127.0.0.1:55432` and the Studio, Studio API, and coordinator health endpoints were reachable.
- No tracked source, runtime database, credential, or execution record was modified in this assessment.

## Coordinator launch audit and activation

Port 8080 is owned by PID `15720`, started `2026-11-01 17:30:25`, running `target/m11_2-acceptance/debug/agentrix-coordinator.exe`. Its command line contains only the executable path. Parent PID `8440` no longer exists. The private ignored runtime file contains operator/worker/vault test material, but not the coordinator database URL or a complete launch configuration. The root `.env` has provider/cloud settings, but no authoritative coordinator database URL, dedicated worker-token map, or vault master key. Secret values were not output or copied into this report.

The current source-built binary is `target/m11_3-acceptance/debug/agentrix-coordinator.exe`; it is not serving traffic. I did not stop PID 15720 or start the new binary with reconstructed values, since doing so could change the database, break worker authentication, or make saved credentials unreadable.

### Safe restart procedure after restoring the trusted configuration

Run at the repository root in the PowerShell session populated by the approved local secret source. Do not put values in command arguments or this report.

```powershell
$env:AGENTRIX_PERSISTENCE_MODE = 'postgres'
$env:AGENTRIX_EXECUTION_MODE = 'remote'
$env:AGENTRIX_WORKER_CONTROL_PLANE = 'enabled'
# Restore from the existing trusted source without echoing values:
# AGENTRIX_DATABASE_URL
# AGENTRIX_WORKER_AUTH_TOKENS_JSON (dedicated worker UUID -> token map)
# AGENTRIX_CREDENTIAL_MASTER_KEY_V<version> and active key version
# Preserve existing bind, migration, logging, and pool settings.

foreach ($name in @('AGENTRIX_DATABASE_URL', 'AGENTRIX_WORKER_AUTH_TOKENS_JSON')) {
  if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) {
    throw "Required coordinator setting is missing: $name"
  }
}
$vaultKeys = @(Get-ChildItem Env:AGENTRIX_CREDENTIAL_MASTER_KEY_V* -ErrorAction SilentlyContinue)
$hasVaultKey = $vaultKeys.Count -gt 0 -or
  -not [string]::IsNullOrWhiteSpace($env:AGENTRIX_CREDENTIAL_MASTER_KEY)
if (-not $hasVaultKey) { throw 'Credential-vault key is missing; coordinator not started.' }
$bind = if ($env:AGENTRIX_HTTP_ADDR) { $env:AGENTRIX_HTTP_ADDR } else { '127.0.0.1:8080' }
if ($bind -ne '127.0.0.1:8080') {
  throw 'Coordinator bind must remain loopback on port 8080.'
}
if (Get-NetTCPConnection -State Listen -LocalPort 8080 -ErrorAction SilentlyContinue) {
  throw 'Port 8080 is occupied. Identify and safely stop only the verified Agentrix coordinator.'
}
$binary = (Resolve-Path 'target/m11_3-acceptance/debug/agentrix-coordinator.exe').Path
$proc = Start-Process -FilePath $binary -WorkingDirectory (Get-Location).Path -PassThru -WindowStyle Hidden
try {
  $ready = $false
  for ($i = 0; $i -lt 30; $i++) {
    try {
      $health = Invoke-RestMethod 'http://127.0.0.1:8080/health/ready' -TimeoutSec 2
      if ($health) { $ready = $true; break }
    } catch { Start-Sleep -Seconds 1 }
  }
  if (-not $ready) { throw 'Coordinator readiness did not succeed; inspect its service log.' }
  $workerMap = ConvertFrom-Json -InputObject $env:AGENTRIX_WORKER_AUTH_TOKENS_JSON -AsHashtable
  if ($workerMap -isnot [System.Collections.IDictionary] -or $workerMap.Count -eq 0) {
    throw 'The dedicated worker-token map is invalid; worker readiness cannot be verified.'
  }
  $workerReady = $false
  for ($i = 0; $i -lt 30 -and -not $workerReady; $i++) {
    foreach ($entry in $workerMap.GetEnumerator()) {
      try {
        $null = Invoke-RestMethod `
          -Uri "http://127.0.0.1:8080/v1/workers/$($entry.Key)" `
          -Headers @{ Authorization = "Bearer $($entry.Value)" } -TimeoutSec 2
        $workerReady = $true
        break
      } catch { }
    }
    if (-not $workerReady) { Start-Sleep -Seconds 1 }
  }
  if (-not $workerReady) { throw 'No worker registered with the configured dedicated identity.' }
  "Coordinator PID $($proc.Id) is ready. No secret values displayed."
} catch {
  Stop-Process -Id $proc.Id -ErrorAction SilentlyContinue
  throw
}
```

This is a documented template, **not an executed restart**. Before use, restore the complete trusted configuration and verify the worker-token map and active vault key versions against the existing worker and database. Readiness alone does not prove worker registration or M7 authorization.

Safe shutdown for a planned restart is limited to the PID currently owning port 8080 after confirming its executable path:

```powershell
$listener = Get-NetTCPConnection -State Listen -LocalPort 8080 -ErrorAction Stop | Select-Object -First 1
$candidate = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)"
if (-not $candidate.ExecutablePath -or $candidate.ExecutablePath -notmatch '\\Agentrix\\target\\[^\\]+\\debug\\agentrix-coordinator\.exe$') {
  throw 'Port 8080 is not owned by a recognized Agentrix coordinator; refusing to stop it.'
}
Stop-Process -Id $candidate.ProcessId
Wait-Process -Id $candidate.ProcessId -Timeout 20
if (Get-NetTCPConnection -State Listen -LocalPort 8080 -ErrorAction SilentlyContinue) {
  throw 'Port 8080 remains occupied; do not start another coordinator.'
}
```

Do not run this until the launch configuration is restored and recorded securely; stopping the current process is not authorized by this report.

## Replacement-attempt status

Read-only inspection found the reference recovery execution still persisted in the isolated PostgreSQL database as `COMPLETED`, with four completed steps:

- Execution `662949a8-dafd-4ecf-92e1-ece7f9b93e1a`
- Original inference `7b143315-e412-4c93-ac60-236c91391468` (`OUTCOME_UNKNOWN` in prior verified evidence)
- Authorized replacement `c8ae0534-7c79-4e37-b41b-b8f31f0d78fc` (`SUCCEEDED` in prior verified evidence)
- Read-only query in schema `m11_final_acceptance_20261031_2202` reconfirmed the original/replacement states and four completed steps.

The serving coordinator predates the new response fields. Replacement-status API/browser behavior was not verified against an updated coordinator. Existing M11.2.2 browser acceptance remains historical evidence only. No inference was submitted during this assessment.

## PostgreSQL and pgvector

- Isolated test database `agentrix_test_m11`, PostgreSQL 18.6, separate from the application database.
- Before extension setup, custom-format backups for `agentrix_test_m11` and `agentrix_test_app` existed; `pg_restore --list` verified their contents.
- pgvector 0.8.7 was built against PostgreSQL 18. Its extension files were copied into an ignored private path and source/destination SHA-256 hashes matched.
- Database-scoped `extension_control_path` and `dynamic_library_path` settings were applied only to `agentrix_test_m11`. Protected PostgreSQL directories, binaries, data directory, and application database were unchanged.
- `CREATE EXTENSION IF NOT EXISTS vector` succeeded. A transaction verified vector inserts, HNSW index creation, and nearest-neighbor similarity, then rolled back the temporary table/index.
- Repository integration `tests/test_vectordb_integrations.py::test_pgvector_read_only_query_against_disposable_database`: **1 passed** using a unique temporary table.
- No extension was enabled in the application database; its RAG readiness remains unverified.

Official references: [PostgreSQL 18 client settings](https://www.postgresql.org/docs/18/runtime-config-client.html) documents database-scoped extension/library search paths; [pgvector README](https://github.com/pgvector/pgvector/blob/master/README.md) documents the Windows build/install path.

## Redis

No listener was found on ports 6379 or 6380; `redis-server`/`redis-cli` were unavailable, and Docker engine inspection returned no server information. The coordinator reports Redis `not_configured`; PostgreSQL polling fallback is active. Live publish/consume, disconnect/reconnect, and restart acceptance were not run. No Redis service, package, or volume was changed.

## Performance and full-stack acceptance

The requested 30 successful workflows at concurrency 1, 5, and 10, plus strict replay and Redis/fallback comparisons, were **not run**. The trusted launch configuration is incomplete, Redis is unavailable, and the prior runtime had only one authenticated Python worker. Running 5/10 concurrency without independent authenticated workers would not produce valid measurements. No figures are inferred from tests or historical reports.

No fresh four-node inference, strict replay, or crash/recovery workflow was submitted. No paid provider was used. Historical M11.2.2 execution/replay evidence remains preserved.

The existing Playwright test `e2e/m1122-recovery-finalization.spec.ts` was rerun against the live Studio/coordinator with the local operator credential loaded from the ignored private runtime file into the test process only. Result: **1 passed** in 13.9 seconds. It reloaded the completed execution and recovery audit, confirmed the original `OUTCOME_UNKNOWN` display, and independently read the fixture counter **2 → 2** (no request-log increase). It verifies the previously accepted M11.2.2 recovery journey; the stale coordinator means it does not verify the new M11.3 replacement-status fields. Screenshot outputs are under ignored `target/m11-final-acceptance-private/m1122-evidence/`.

## Regression results

| Check | Command/result |
|---|---|
| PostgreSQL integration | `cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --test postgres_integration -- --test-threads=1` — **35 passed, 0 failed** |
| Coordinator unit | `cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --lib` — **58 passed, 0 failed** |
| Rust formatting | `cargo fmt --all -- --check` — passed |
| Rust Clippy | `cargo clippy --target-dir target/m11_3-acceptance -p agentrix-coordinator --all-targets -- -D warnings` — passed |
| Python | `.venv\Scripts\python.exe -m pytest -q -o faulthandler_timeout=180 -o faulthandler_exit_on_timeout=true --basetemp=target/m11-final-acceptance-private/pytest-m1131-full` — **1,259 passed, 16 skipped, 9 deselected** |
| Ruff | `.venv\Scripts\ruff.exe check .` — passed |
| mypy | `.venv\Scripts\mypy.exe packages/python-sdk/src` — passed, 130 source files |
| Frontend tests | `npm test -- --run` — **282 passed, 34 test files** |
| Frontend typecheck | `npm run typecheck` — passed |
| Frontend lint | `npm run lint` — passed |
| Frontend production build | `npm run build` — passed; Vite transformed 2,745 modules |
| Browser | `node node_modules/playwright/cli.js test e2e/m1122-recovery-finalization.spec.ts --project=local-stack --workers=1 --reporter=line` — **1 passed**; fixture count remained 2 → 2. New response field remains unverified |

The PostgreSQL tests targeted only the isolated test database. No database was reset or dropped.

The isolated PostgreSQL tests used `AGENTRIX_TEST_DATABASE_URL=postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_m11`. The pgvector test used `AGENTRIX_PGVECTOR_TEST_DSN=postgresql://agentrix_test_admin@127.0.0.1:55432/agentrix_test_m11`; both URLs contain no embedded password and identify only the isolated test database.

## Gate summary and next actions

| Gate | Result |
|---|---|
| Host/repository audit | PASS for read-only inspection; history preserved |
| Trusted coordinator launch recovery | BLOCKED: database URL, dedicated worker-token map, and vault-key source are incomplete |
| Latest coordinator activation | BLOCKED to preserve the known-good process and authenticated worker |
| Replacement status end-to-end | BLOCKED by stale serving binary |
| Redis | BLOCKED: no service/engine available |
| pgvector | PASS for isolated PostgreSQL 18 test database; application database untouched |
| Benchmarks | NOT RUN: trusted runtime configuration and authenticated concurrency 5/10 unavailable |
| Regression | Rust DB/unit/format/Clippy, Python, and frontend tests/typecheck/lint/build passed as listed |
| Full browser/runtime journey | NOT RUN against updated coordinator |

Next safe actions: restore the coordinator's original trusted configuration source; use it to activate the current source-built binary and verify the worker; provide an approved Redis service if live wakeup acceptance is required; authorize pgvector separately for the application database after its own backup; then verify the replacement-status UI and run measured benchmarks.
