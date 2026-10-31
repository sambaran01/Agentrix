# Agentrix Disk Usage Audit and Safe Cleanup

**Audit date:** 2026-10-31
**Scope:** `C:\Users\Lenovo\Desktop\Agentrix`
**Method:** non-following recursive Python `scandir` walk for logical file sizes/counts; Robocopy `/L` cross-check; PowerShell free-space and process checks. No database, Docker volume, Git history, dependency tree, model, source, or acceptance report was intentionally deleted.

## Summary

| Measure | Before | After | Change |
|---|---:|---:|---:|
| Repository logical size | 77.88 GB | 47.50 GB | **−30.38 GB** |
| Files | 327,878 | 258,905 | −68,973 |
| Directories | 65,259 | 63,811 | −1,448 |
| C: free space observed | 5.30 GB | 71.14 GB | +65.84 GB |

Sizes use decimal GB (1 GB = 1,000,000,000 bytes). The initial full scan included its temporary 2,384-byte auditor file; that file was excluded from the reported baseline. The final scan included a temporary 2,315-byte auditor file, also excluded from the final figures. There were no scan errors.

The net logical reduction is attributable to **30,389,684,347 bytes of generated cache files removed**, offset by about 9.3 MB of artifacts created by the requested lightweight Cargo check. The C: free-space readings changed asynchronously during cleanup; their 65.84 GB increase is larger than the files removed, so this report does not attribute the full free-space delta solely to the listed deletions.

Robocopy’s listing pass reported 76,091,726,587 bytes, 226,758 files, and 44,199 directories. It omits hidden/system entries that the Python walk counted. The Python result (77,882,716,877 bytes, 327,879 files, 65,259 directories including the temporary auditor) matches the reported repository scale of roughly 72.4 GiB far more closely. The supplied count (328,123 files / 65,414 folders) is 244 files / 155 folders higher than this walk; the walker did not follow symlinks/reparse directories, so the difference may reflect those entries or measurement timing. No inaccessible paths were reported.

## Why the repository grew to 72.4 GB

Rust build output accounted for **76.10 GB of the 77.88 GB initial logical size**. Cargo had accumulated many isolated targets in `target/` in addition to the active `target/debug` and `target/release` trees. Each target contains a second set of dependencies, coordinator libraries, test executables, PDB symbols, and build scripts.

The largest single cache was `target/debug/incremental` at **22.81 GB / 51,408 files**. `target/observability-otel/debug/incremental` contained another **6.58 GB / 16,164 files**. These caches store compiler intermediates, not source or runnable test evidence. Additional milestone-specific target directories contain duplicated `.rlib`, `.pdb`, and dependency output. The largest individual files are Rust coordinator libraries and Windows PDBs.

Other material contributors were much smaller: `agentrix-overview` initially held a 385 MB Webpack cache, `.uv-cache` was 279 MB, `.venv` 275 MB, and `web` 264 MB. The Python and frontend dependency directories were preserved.

## Top-level directory inventory after cleanup

| Directory | Size (GB) | Files | Classification | Action |
|---|---:|---:|---|---|
| `target/` | 46.174 | 157,859 | Regenerable build outputs; mixed with active outputs | Kept active `debug` and `release`; kept other test targets pending review |
| `agentrix-overview/` | 0.337 | 19,377 | App/workspace plus dependencies | Preserved; removed only its Webpack cache |
| `.uv-cache/` | 0.279 | 15,287 | Downloaded package cache | Preserved for offline/reproducible installs |
| `.venv/` | 0.275 | 19,575 | Python environment | Preserved; active Python processes were present during initial check |
| `web/` | 0.264 | 22,443 | Frontend source/dependencies | Preserved |
| `.agentrix/` | 0.136 | 23,194 | Local app state, evaluations, SQLite artifacts | Preserved as user/application data |
| `.git/` | 0.025 | 50 | Git history/index | Preserved |
| `tests/` | 0.006 | 265 | Test source/fixtures | Preserved |
| `packages/` | 0.003 | 262 | Python source | Preserved |
| `crates/` | 0.001 | 89 | Rust source/migrations | Preserved |
| `docs/` | 0.001 | 108 | Documentation/evidence | Preserved |
| `benchmarks/` | 0.001 | 39 | Benchmark source/artifacts | Preserved |
| `scripts/` | 0.0004 | 26 | Project scripts | Preserved; added acceptance Cargo wrapper |
| `.m10-pytest-final/` | 0.0003 | 127 | Historical test artifacts | Preserved as potentially useful evidence |
| `.m10-pytest-existing/` | 0.0003 | 112 | Historical test artifacts | Preserved as potentially useful evidence |
| `tasks/` | 0.0001 | 26 | Task files | Preserved |
| `.superpowers/` | 0.00005 | 11 | Project workflow metadata | Preserved |
| `scenarios/` | 0.00002 | 20 | Scenario fixtures | Preserved |
| `examples/` | 0.00002 | 3 | Examples | Preserved |
| `.github/` | 0.00002 | 1 | Repository configuration | Preserved |
| `.m10-pytest-tmp/` | 0.00002 | 14 | Historical test output | Preserved; contents not judged disposable |
| `dist/` | 0.000003 | 3 | Small generated output | Preserved |

Empty `targetpytest-provider-*` directories were also observed at the root. They contain no files and consume negligible space; left in place.

## Largest remaining directories

Nested rows overlap their parent rows and must not be added together. All sizes are decimal GB. “Generated / review” means Cargo output, but the directory may contain test executables used to reproduce historical acceptance evidence; it was retained pending explicit evidence review.

| Directory | Size (GB) | Files | Classification | Recommended action |
|---|---:|---:|---|---|
| `target/` | 46.174 | 157,859 | Generated, mixed active and historical | Keep active targets; review isolated targets one by one |
| `target/debug/` | 22.867 | 14,564 | Generated; active coordinator/worker target | Preserve |
| `target/debug/deps/` | 21.917 | 6,772 | Generated dependencies/tests | Preserve current runnable/test artifacts |
| `target/observability-otel/` | 9.983 | 3,716 | Isolated Cargo output, historical acceptance | Review before deletion |
| `target/observability-otel/debug/` | 9.983 | 3,714 | Isolated Cargo output | Review before deletion |
| `target/observability-otel/debug/deps/` | 9.169 | 1,231 | Test binaries/dependencies | Preserve as acceptance evidence unless approved |
| `target/rc1-lowmem/` | 2.746 | 5,125 | Isolated Cargo output | Review before deletion |
| `target/rc1-lowmem/debug/` | 2.746 | 5,123 | Isolated Cargo output | Review before deletion |
| `target/rc1-lowmem/debug/deps/` | 2.463 | 1,719 | Test binaries/dependencies | Review before deletion |
| `target/m7-approval/` | 1.983 | 2,519 | M7 build/test output | Preserve acceptance binaries pending review |
| `target/m7-approval/debug/` | 1.983 | 2,517 | M7 build/test output | Preserve acceptance binaries pending review |
| `target/release/` | 1.659 | 3,949 | Generated; release coordinator process observed initially | Preserve |
| `target/m7-approval/debug/deps/` | 1.648 | 736 | M7 test binaries/dependencies | Preserve pending review |
| `target/release/deps/` | 1.420 | 1,229 | Release dependencies | Preserve |
| `target/ui-fixes/` | 1.007 | 2,786 | Isolated Cargo output | Review before deletion |
| `target/ui-fixes/debug/` | 1.007 | 2,784 | Isolated Cargo output | Review before deletion |
| `target/operator-recovery/` | 0.996 | 2,493 | Operator recovery test output | Preserve acceptance evidence pending review |
| `target/operator-recovery/debug/` | 0.996 | 2,492 | Operator recovery test output | Preserve pending review |
| `target/provider-security/` | 0.996 | 2,471 | Provider security test output | Preserve acceptance evidence pending review |
| `target/provider-security/debug/` | 0.996 | 2,469 | Provider security test output | Preserve pending review |
| `target/real-metrics-release/` | 0.893 | 2,989 | Isolated release target | Review before deletion |
| `target/real-metrics-release/release/` | 0.893 | 2,987 | Isolated release target | Review before deletion |
| `target/provider-security/debug/deps/` | 0.847 | 690 | Security test binaries/dependencies | Preserve pending review |
| `target/operator-recovery/debug/deps/` | 0.847 | 690 | Recovery test binaries/dependencies | Preserve pending review |
| `target/ui-fixes/debug/deps/` | 0.847 | 690 | Test binaries/dependencies | Review before deletion |
| `target/real-metrics-release/release/deps/` | 0.770 | 939 | Release dependencies | Review before deletion |
| `target/debug/build/` | 0.345 | 1,364 | Generated build scripts | Regenerable; retained for active target |
| `target/release-uv-cache/` | 0.338 | 21,064 | Cache-like isolated target; purpose uncertain | Preserve pending confirmation |
| `agentrix-overview/` | 0.337 | 19,377 | App and dependencies | Preserve |
| `target/fullstack-acceptance-pg-20261028/` | 0.307 | 2,541 | Historical PostgreSQL acceptance target | Preserve evidence pending review |

## Top 50 largest files

All entries are generated Rust libraries, executables’ PDB symbols, or a build artifact. Sizes are decimal MB. Their locations were retained; the two incremental cache trees containing many smaller intermediates were removed.

| # | File | MB |
|---:|---|---:|
| 1 | `target/debug/deps/libagentrix_coordinator-442aafcd987ab3a2.rlib` | 313.2 |
| 2 | `target/debug/libagentrix_coordinator.rlib` | 306.3 |
| 3 | `target/debug/deps/libagentrix_coordinator-2177be9a569d3199.rlib` | 291.6 |
| 4 | `target/debug/deps/libagentrix_coordinator-458fa4d88553c5a7.rlib` | 288.2 |
| 5 | `target/debug/deps/libagentrix_coordinator-6a3ab71c40527591.rlib` | 283.4 |
| 6 | `target/debug/deps/libagentrix_coordinator-b0600cfed1a41671.rlib` | 283.1 |
| 7 | `target/observability-otel/debug/libagentrix_coordinator.rlib` | 280.3 |
| 8 | `target/observability-otel/debug/deps/libagentrix_coordinator-5578d6a43a880039.rlib` | 280.3 |
| 9 | `target/observability-otel/debug/deps/libagentrix_coordinator-4e7a9bfdbaf538bf.rlib` | 276.9 |
| 10 | `target/m7-approval/debug/deps/libagentrix_coordinator-6a3ab71c40527591.rlib` | 261.9 |
| 11 | `target/observability-otel/debug/deps/libagentrix_coordinator-351f9801bb0904d4.rlib` | 213.9 |
| 12 | `target/observability-otel/debug/deps/libagentrix_coordinator-573dd3f23636eb0b.rlib` | 213.5 |
| 13 | `target/debug/deps/libagentrix_coordinator-351f9801bb0904d4.rlib` | 204.5 |
| 14 | `target/debug/deps/libagentrix_coordinator-573dd3f23636eb0b.rlib` | 203.6 |
| 15 | `target/debug/deps/libagentrix_coordinator-4830b863bf13b895.rlib` | 202.1 |
| 16 | `target/debug/deps/libagentrix_coordinator-25c30d92a1140993.rlib` | 202.0 |
| 17 | `target/debug/deps/libagentrix_coordinator-fdd31d191da624c2.rlib` | 201.1 |
| 18 | `target/debug/deps/libagentrix_coordinator-df335387af7cf313.rlib` | 201.1 |
| 19 | `target/debug/deps/agentrix_coordinator-3068f8e344a860dd.pdb` | 187.7 |
| 20 | `target/observability-otel/debug/deps/agentrix_coordinator.pdb` | 182.8 |
| 21 | `target/observability-otel/debug/agentrix_coordinator.pdb` | 182.8 |
| 22 | `target/debug/deps/agentrix_coordinator.pdb` | 176.0 |
| 23 | `target/observability-otel/debug/deps/execution_integration-7a17ebb59dfb49fb.pdb` | 174.8 |
| 24 | `target/observability-otel/debug/deps/postgres_integration-c8c2225d8b3541cf.pdb` | 174.7 |
| 25 | `target/debug/deps/execution_integration-b7e420f9553bc958.pdb` | 173.8 |
| 26 | `target/debug/deps/postgres_integration-6252681724da89fe.pdb` | 173.8 |
| 27 | `target/observability-otel/debug/deps/remote_execution_integration-2d62c0190f4817f0.pdb` | 171.9 |
| 28 | `target/observability-otel/debug/deps/console_api-fba42912aa8074dd.pdb` | 170.9 |
| 29 | `target/debug/deps/remote_execution_integration-c796009ce49e8bac.pdb` | 170.8 |
| 30 | `target/observability-otel/debug/deps/agentrix_coordinator-6dcbca2c90758af4.pdb` | 170.7 |
| 31 | `target/observability-otel/debug/deps/worker_http-4bf2580c8eaf930a.pdb` | 170.1 |
| 32 | `target/debug/deps/console_api-5a648bae349d6653.pdb` | 170.0 |
| 33 | `target/observability-otel/debug/deps/http_contract-d0a038b68e8775ff.pdb` | 169.2 |
| 34 | `target/debug/deps/worker_http-7a85795985f8d5bb.pdb` | 169.1 |
| 35 | `target/debug/deps/http_contract-5f165252f3732248.pdb` | 168.1 |
| 36 | `target/debug/deps/postgres_integration-51472b6b1c2084f7.pdb` | 165.1 |
| 37 | `target/debug/deps/agentrix_coordinator-c024dd794574e827.pdb` | 164.8 |
| 38 | `target/observability-otel/debug/deps/redis_lifecycle_acceptance-2e36016ed6bd44d2.pdb` | 164.8 |
| 39 | `target/observability-otel/debug/deps/redis_hint_security-376c51fe31e3d184.pdb` | 163.5 |
| 40 | `target/observability-otel/debug/deps/fault_injection_process-afb4bc3e245d2882.pdb` | 161.9 |
| 41 | `target/debug/deps/redis_lifecycle_acceptance-6903c9b976174ba3.pdb` | 161.3 |
| 42 | `target/debug/deps/redis_hint_security-0ec11dc36a9d14f0.pdb` | 160.3 |
| 43 | `target/debug/deps/local_host_boundary-69c25263ce721a75.pdb` | 159.5 |
| 44 | `target/debug/deps/agentrix_coordinator-f7f28e095c3df881.pdb` | 159.2 |
| 45 | `target/debug/deps/agentrix_coordinator-ef88e0f5e37ed1ae.pdb` | 158.7 |
| 46 | `target/debug/deps/fault_injection_process-32cceefe6ac7f746.pdb` | 158.3 |
| 47 | `target/observability-otel/debug/deps/worker_process_acceptance-411e4226cfa7f266.pdb` | 157.3 |
| 48 | `target/debug/deps/redis_lifecycle_acceptance-ada8f292d3f7d75a.pdb` | 157.1 |
| 49 | `target/debug/agentrix_coordinator.pdb` | 156.9 |
| 50 | `target/debug/deps/redis_hint_security-cf4c3110bcb13fd0.pdb` | 156.1 |

## Process and service safety checks

- The initial process inventory found Agentrix CLI processes, a coordinator executable in both `target/release` and `target/debug`, a worker executable in `target/debug`, Python processes, and Edge processes. The active debug/release build outputs were preserved.
- No process was terminated. No Cargo or rustc compiler was observed before incremental cleanup. Later process queries were empty for the queried Agentrix/build names; the services were not deliberately stopped.
- Docker status inspection returned `permission denied` for the Docker API. No Docker stop, volume prune, database operation, or container mutation was attempted.
- `.env` exists and was preserved. PostgreSQL/Redis files or volumes were not accessed for cleanup.

## Cleanup log

| Removed path | Classification | Measured bytes | Files |
|---|---|---:|---:|
| `target/debug/incremental/` | Rust incremental cache | 22,806,949,658 | 51,408 |
| `target/observability-otel/debug/incremental/` | Rust incremental cache | 6,578,237,475 | 16,164 |
| `target/m7-approval/debug/incremental/` | Rust incremental cache | 463,100,114 | 790 |
| `target/operator-recovery/debug/incremental/` | Rust incremental cache | 20,344,051 | 171 |
| `target/provider-security/debug/incremental/` | Rust incremental cache | 20,344,052 | 171 |
| `target/ui-fixes/debug/incremental/` | Rust incremental cache | 20,342,240 | 171 |
| `target/x86_64-unknown-linux-gnu/debug/incremental/` | Rust incremental cache | 22,466,547 | 63 |
| `target/debug/incremental/`, `target/rc1-lowmem/debug/incremental/`, `target/real-metrics-release/release/incremental/`, `target/release/incremental/`, `target/release-m7-process/debug/incremental/` | Empty incremental directories | 0 | 0 |
| `.mypy_cache/` | Python type-check cache | 71,819,493 | 3 |
| `.pytest_cache/` | Pytest cache | 669,298 | 5 |
| `.ruff_cache/` | Ruff cache | 57,486 | 58 |
| `agentrix-overview/node_modules/.cache/webpack/` | Webpack build cache only | 385,353,933 | 9 |

The two `target/debug/incremental` entries above refer to the initial populated directory and the empty directory recreated by the lightweight check; the populated cache was removed once, then the empty directory was removed in the final sweep. `target/m11-acceptance/` was already absent at audit start after a prior interrupted cleanup; it was not part of this task’s deletion log.

Total generated cache bytes removed: **30,389,684,347 bytes (30.39 decimal GB)**. A shared/standard `target/` build was run afterward; it did not recreate incremental caches.

## Preserved paths and evidence

- `target/debug/`, `target/release/`, `target/observability-otel/debug/deps/`, and isolated milestone targets containing test executables or PDBs.
- `.git/`, all source and test files, Cargo/Python/frontend manifests and lockfiles, migrations, docs, benchmark source and evidence, `.env`, `.agentrix/` local state, `.venv/`, `.uv-cache/`, frontend `node_modules/`, and model/dependency assets.
- All root `.m10-pytest-*` directories and historical Campaign C artifacts.


## Follow-up review: isolated Cargo targets (2026-10-31)

The seven isolated targets listed above were reviewed individually. Their directory modification times and sizes below were captured immediately before removal. Each contained only Cargo output under `debug/` or `release/` plus Cargo metadata/lock files at its root. They contained no screenshots, logs, reports, databases, source, or benchmark results. Historical acceptance reports and commands are retained separately under `docs/`, `scripts/`, and other evidence paths; compiled executables and test binaries can be rebuilt from the preserved source and lockfiles. No process named Agentrix, Cargo, or rustc was running at the final process check. The repository's shared `target/debug/` and `target/release/` were explicitly kept.

| Isolated target | Size (bytes; decimal GB) | Files | Directory modified | Purpose | In use / unique evidence | Action |
| --- | ---: | ---: | --- | --- | --- | --- |
| `target/observability-otel/` | 9,982,589,329 (9.983 GB) | 3,716 | 2026-10-24 20:01:54 | OTEL-feature coordinator/worker build and test dependencies | No matching active process; only regenerable Cargo output | Removed |
| `target/rc1-lowmem/` | 2,746,211,715 (2.746 GB) | 5,125 | 2026-10-28 13:56:44 | Low-memory RC1/M10 process-test build | No matching active process; acceptance report/log evidence is separate | Removed |
| `target/m7-approval/` | 1,983,433,814 (1.983 GB) | 2,519 | 2026-10-26 16:49:27 | M7 approval test build | No matching active process; only regenerable Cargo output | Removed |
| `target/ui-fixes/` | 986,253,413 (0.986 GB) | 2,615 | 2026-10-27 00:30:12 | Isolated UI-fix Rust build | No matching active process; only regenerable Cargo output | Removed |
| `target/operator-recovery/` | 976,068,027 (0.976 GB) | 2,322 | 2026-10-31 14:57:30 | Operator-recovery Rust build | No matching active process; only regenerable Cargo output | Removed |
| `target/provider-security/` | 975,901,479 (0.976 GB) | 2,300 | 2026-10-31 12:07:01 | Provider-security Rust build | No matching active process; only regenerable Cargo output | Removed |
| `target/real-metrics-release/` | 892,693,181 (0.893 GB) | 2,989 | 2026-10-26 22:24:05 | Isolated release-profile build | No matching active process; only regenerable Cargo output | Removed |

Total logical file size removed: **18,543,150,958 bytes (18.543 GB decimal; 17.27 GiB)**. The filesystem's reported free-space increase across this follow-up was **17,503,383,552 bytes** (from 71,876,726,784 to 89,380,110,336 bytes free; 16.30 GB decimal). The difference reflects filesystem allocation/measurement behavior; the measured free-space delta is the additional space available to the system. `ui-fixes` and the first three targets were removed during the first bounded deletion pass; the remaining three were removed in a separately verified pass after confirming the shared targets remained untouched.

Post-cleanup verification: all seven isolated paths are absent; `target/debug/agentrix-coordinator.exe` (20,283,392 bytes), `target/debug/agentrix-worker.exe` (13,469,696 bytes), and `target/release/agentrix-coordinator.exe` (13,803,520 bytes) remain present. `git status --short` showed no deleted tracked paths. Existing uncommitted source and evidence changes were left untouched.

## Recurrence prevention

- Added `scripts/cargo_acceptance.ps1`. It sets `CARGO_INCREMENTAL=0` for the command and explicitly reuses the repository’s single `target/` root:

  ```powershell
  .\scripts\cargo_acceptance.ps1 -Operation check -CargoArguments @('-p','agentrix-coordinator')
  .\scripts\cargo_acceptance.ps1 -Operation test -CargoArguments @('--workspace')
  ```

- Use the wrapper for acceptance checks instead of creating a new `CARGO_TARGET_DIR` or milestone-specific `--target-dir` on each run. Use the normal Cargo defaults for interactive development when incremental compilation is valuable; periodically remove only verified inactive `incremental` directories when disk pressure warrants it.
- `target/` is already ignored by the root `.gitignore`; `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, and `.venv/` are ignored. `web/.gitignore` already ignores `node_modules/`, `playwright-report/`, and `test-results/`. No ignore rules needed changing.
- No production/release profile or debug-symbol settings were changed. Reduced debug information remains an optional local optimization, not a silent project-wide behavior change.

## Verification

```powershell
.\scripts\cargo_acceptance.ps1 -Operation check -CargoArguments @('-p','agentrix-coordinator')
# passed: Finished dev profile in 59.59s; CARGO_INCREMENTAL=0; target-dir=target

git diff --check
# passed; Git emitted only existing LF-to-CRLF working-tree warnings

git diff --name-status --diff-filter=D
# no source/document/test deletions
```

Important files were checked after cleanup: `README.md`, `ROADMAP.md`, `ARCHITECTURE.md`, Cargo and Python manifests/lockfiles, frontend package manifests/lockfile, migrations `0015` and `0016`, `docs/M11_1_FINAL_ACCEPTANCE.md`, and `.env` all remain present.
