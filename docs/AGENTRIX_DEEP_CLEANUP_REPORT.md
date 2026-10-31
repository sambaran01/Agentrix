# Agentrix Deep Repository Cleanup

**Audit date:** 2026-10-31  
**Branch/revision at audit start:** `main` / `a5374f95867814f76671e5143980b68ac5b4716e`  
**Scope:** repository files, tracked changes, ignored local state, build/test outputs, and project references.

## Outcome

No source module, dependency, migration, script, asset, database, credential, executable, or historical test/benchmark artifact was removed. The audit did not establish that any such file was dead or redundant. Seven stale pytest temporary roots were verified to contain zero files and 59 nested empty directories, then removed (66 directories total, zero file bytes). Also removed regenerable Python bytecode/Ruff cache files from 28 cache directories (351 files, 7,315,568 bytes). Added an ignore rule for those root-level `targetpytest-provider-*` temporary trees. Available C: space increased by 8,146,944 bytes during the cache deletion; empty directory metadata was not separately measured.

Three small Rust lint fixes were made while validating the repository: a redundant field initializer in `app.rs`, a test-only `format!` around `String::repeat`, and an explicit `dead_code` allowance for a helper shared across integration-test binaries but used only by PostgreSQL tests. No runtime behavior changed.

## Repository size and largest areas

File sizes are logical bytes, not allocated disk blocks. The before snapshot was taken before cleanup; the after-cleanup snapshot was taken before verification commands generated build/cache output.

| Snapshot | Bytes | Files | Notes |
| --- | ---: | ---: | --- |
| Before cleanup | 28,959,265,097 | 237,346 | Includes ignored data, dependencies, Cargo targets, `.git`, and local state |
| After cleanup, before checks | 28,959,265,123 | 237,346 | Same files; `.gitignore` grew by 26 bytes; 66 empty directories removed |
| After checks, before this report/commit | 28,974,619,732 | 237,664 | Verification added 15,354,609 bytes and 318 generated files, mostly shared Cargo output and Python caches |
| After generated cache cleanup, before this report/commit | 28,967,304,164 | 237,313 | Removed 351 Python bytecode/Ruff cache files (7,315,568 logical bytes); verification outputs not all removed |

No pre-cleanup C: free-space sample was captured, so a physical free-space delta for the empty pytest trees is unavailable. During bytecode/Ruff cache deletion, C: free space increased from 96,923,525,120 to 96,931,672,064 bytes (8,146,944 bytes). The earlier post-check sample was 96,853,004,288 bytes.

Largest root areas after checks:

| Area | Bytes | Files | Classification / action |
| --- | ---: | ---: | --- |
| `target/` | 27,645,760,881 | 136,544 | Shared Rust outputs plus preserved acceptance artifacts; retained |
| `agentrix-overview/` | 336,636,699 | 19,377 | Product-film source, media, and dependencies; retained |
| `.uv-cache/` | 278,608,568 | 15,287 | Downloaded Python/build dependencies useful for offline work; retained |
| `.venv/` | 274,580,316 | 19,593 | Active project environment; retained |
| `web/` | 263,841,704 | 22,443 | Studio source, installed dependencies, and ignored build output; retained |
| `.agentrix/` | 135,758,245 | 23,194 | Local databases, evaluation artifacts, and state; retained |
| `.git/` | 24,752,463 | 76 | Git history and metadata; retained |
| `tests/` | 6,411,365 | 268 | Test source and fixtures; retained |
| `packages/` | 2,690,091 | 262 | SDK source; retained |
| `crates/` | 1,478,839 | 89 | Rust source and migrations; retained |
| `docs/` | 1,340,690 | 109 | Architecture and acceptance evidence; retained |
| `benchmarks/` | 761,471 | 39 | Benchmark source; retained |
| `.m10-pytest-final/` | 333,515 | 127 | Historical generated test recordings/reports; retained as evidence |
| `.m10-pytest-existing/` | 315,511 | 112 | Historical generated test recordings/reports; retained as evidence |

The largest child areas under `target/` include `debug/` (22.88 GB), `release/` (1.66 GB), `release-uv-cache/` (338 MB), `fullstack-acceptance-pg-20261028/` (307 MB), `release-envs/` (268 MB), `rc1-web-clean/` (221 MB), and `m8-venv/` (212 MB). These include current/shared compilation, local environments, or acceptance-specific state. They were not assumed to be disposable and were preserved. The benchmark results, M10/Campaign C evidence, and local PostgreSQL/Agentrix state remain intact.

The 30 largest files at the post-check snapshot are all Rust `.rlib`/`.pdb` compiler outputs in the shared `target/debug`; they are not committed. They were retained because the shared target is required for ongoing M11.1 work.

| Bytes | Largest file |
| ---: | --- |
| 313,188,548 | `target/debug/deps/libagentrix_coordinator-442aafcd987ab3a2.rlib` |
| 306,253,188 | `target/debug/libagentrix_coordinator.rlib` |
| 291,621,158 | `target/debug/deps/libagentrix_coordinator-2177be9a569d3199.rlib` |
| 288,163,036 | `target/debug/deps/libagentrix_coordinator-458fa4d88553c5a7.rlib` |
| 283,376,722 | `target/debug/deps/libagentrix_coordinator-6a3ab71c40527591.rlib` |
| 283,129,486 | `target/debug/deps/libagentrix_coordinator-b0600cfed1a41671.rlib` |
| 204,488,824 | `target/debug/deps/libagentrix_coordinator-351f9801bb0904d4.rlib` |
| 203,569,266 | `target/debug/deps/libagentrix_coordinator-573dd3f23636eb0b.rlib` |
| 202,113,260 | `target/debug/deps/libagentrix_coordinator-4830b863bf13b895.rlib` |
| 202,000,288 | `target/debug/deps/libagentrix_coordinator-25c30d92a1140993.rlib` |
| 201,060,046 | `target/debug/deps/libagentrix_coordinator-fdd31d191da624c2.rlib` |
| 201,056,468 | `target/debug/deps/libagentrix_coordinator-df335387af7cf313.rlib` |
| 187,748,352 | `target/debug/deps/agentrix_coordinator-3068f8e344a860dd.pdb` |
| 176,009,216 | `target/debug/deps/agentrix_coordinator.pdb` |
| 173,830,144 | `target/debug/deps/execution_integration-b7e420f9553bc958.pdb` |
| 173,756,416 | `target/debug/deps/postgres_integration-6252681724da89fe.pdb` |
| 170,807,296 | `target/debug/deps/remote_execution_integration-c796009ce49e8bac.pdb` |
| 169,996,288 | `target/debug/deps/console_api-5a648bae349d6653.pdb` |
| 169,062,400 | `target/debug/deps/worker_http-7a85795985f8d5bb.pdb` |
| 168,112,128 | `target/debug/deps/http_contract-5f165252f3732248.pdb` |
| 165,138,432 | `target/debug/deps/postgres_integration-51472b6b1c2084f7.pdb` |
| 164,777,984 | `target/debug/deps/agentrix_coordinator-c024dd794574e827.pdb` |
| 161,320,960 | `target/debug/deps/redis_lifecycle_acceptance-6903c9b976174ba3.pdb` |
| 160,346,112 | `target/debug/deps/redis_hint_security-0ec11dc36a9d14f0.pdb` |
| 159,535,104 | `target/debug/deps/local_host_boundary-69c25263ce721a75.pdb` |
| 159,240,192 | `target/debug/deps/agentrix_coordinator-f7f28e095c3df881.pdb` |
| 158,658,560 | `target/debug/deps/agentrix_coordinator-ef88e0f5e37ed1ae.pdb` |
| 158,322,688 | `target/debug/deps/fault_injection_process-32cceefe6ac7f746.pdb` |
| 157,134,848 | `target/debug/deps/redis_lifecycle_acceptance-ada8f292f7d3d75a.pdb` |
| 156,938,240 | `target/debug/agentrix_coordinator.pdb` |

## Candidate review

| Category | Evidence and decision |
| --- | --- |
| Dead source/modules | No source deletion justified. Rust module wiring, Python worker registration, Studio imports, CLI/runtime paths, tests, and scripts make simple “no import found” checks insufficient. |
| Dependencies | No dependency removed. `cargo-machete` and `deptry` were unavailable; Rust Clippy, Python Ruff, frontend lint/typecheck/tests were used instead. Those checks do not prove package-level dependency irrelevance. |
| Duplicate implementations/assets | No safe duplicates established. The Agentrix product-film assets and separate overview app are intentional project artifacts. |
| Stale documentation | Historical milestone and acceptance reports were preserved. Multiple reports document distinct campaigns and known limitations; age or overlapping subject alone is not grounds for deletion. |
| Temporary output | Removed seven empty `targetpytest-provider-*` trees and regenerable Python bytecode/Ruff caches outside protected environment/build/state roots. Preserved `.m10-pytest-*` recordings/reports and `target/local-full-stack-browser-acceptance`, benchmark results, model assets, and local data. |
| Potentially regenerable environments/caches | Preserved `.uv-cache`, `.venv`, `web/node_modules`, overview `node_modules`, Cargo shared outputs, and acceptance environments to avoid breaking offline development or removing ambiguous evidence. |

## Ignore and growth prevention

The root `.gitignore` excludes `target/`, Python bytecode and test/tool caches, `.env` and `.env.*` except `.env.example`, local Agentrix runs/recordings, local SQLite files and Studio evaluation state, `.m10-pytest-*`, and `targetpytest-provider-*`. `web/.gitignore` excludes `node_modules/`, `dist/`, Playwright reports, and test results; `agentrix-overview/.gitignore` excludes its dependencies/build output. `scripts/cargo_acceptance.ps1` sets `CARGO_INCREMENTAL=0` and reuses the shared root `target/` rather than creating milestone-specific targets. No `git clean`, `cargo clean`, Docker pruning, or database cleanup was run.

## Verification

| Check | Result |
| --- | --- |
| `cargo fmt --all -- --check` | PASS |
| `./scripts/cargo_acceptance.ps1 -Operation clippy -CargoArguments @('--workspace','--all-targets','--','-D','warnings')` | PASS |
| `./scripts/cargo_acceptance.ps1 -Operation test -CargoArguments @('-p','agentrix-core','--lib')` | PASS, 7 tests |
| `./scripts/cargo_acceptance.ps1 -Operation test -CargoArguments @('--workspace','--lib')` | BLOCKED: `aws-lc-sys` could not build; NASM unavailable and MSVC `lib.exe` failed with LNK1114/access denied while replacing its archive |
| `ruff check .` | PASS |
| `ruff format --check .` | PASS, 406 files already formatted |
| `.venv/Scripts/python.exe -m pytest -q -rs` | INCONCLUSIVE: run made no progress beyond initial collection/output and was manually interrupted; not counted as a pass |
| Focused Python worker tests (`test_worker_agent_nodes.py`, `test_worker_credentials.py`, `test_worker_provider_execution.py`) | INCONCLUSIVE: first deterministic worker-chain test did not complete during the bounded observation and was manually interrupted |
| `npm run lint` | PASS |
| `npm test -- --run` | PASS, 34 files / 276 tests |
| `npm run build` | PASS; includes both TypeScript project checks and Vite production bundle |
| PostgreSQL integration tests | NOT RUN: `AGENTRIX_TEST_DATABASE_URL` was unset; no active application database was substituted |
| `git diff --check` | PASS after whitespace cleanup |

No paid inference, database mutation, or Docker operation was performed. The Python runtime test hang and Windows AWS-LC linker failure were observed during verification, not introduced by deleting empty directories. Full M11.1 acceptance remains separate and is not claimed by this cleanup report.

## Git and remaining work

At audit start the worktree was clean at the pushed M11 checkpoint. M11.1 files and reports are retained. Planned commits contain only the three small lint fixes, the pytest temporary-root ignore rule, and this report; local `.agentrix/`, `.m10-pytest-*`, environments, dependencies, and build artifacts are excluded. Remaining cleanup opportunities are to investigate the Python worker test stall, resolve the Windows NASM/LNK1114 build environment, run PostgreSQL integration tests with the existing isolated DSN, and review individual historical `target/` environments only when their evidence and ownership are established.
