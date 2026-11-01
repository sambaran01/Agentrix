# M11.4.2 PostgreSQL Runtime Recovery Acceptance

**Assessment:** 2026-11-01
**Verdict:** PARTIAL PASS — environment inventory and static PL/pgSQL module checks completed; no known-good runtime was available to this executor, so PL/pgSQL and dependent runtime gates remain blocked.
**Starting revision:** `aa3b5fccb32a2961581f4c8a446653ac7f1878b5` on `main`; worktree was clean before this report was added.

## Summary

The SQLSTATE `58P01` failure is not explained by a missing `plpgsql.dll`, wrong PostgreSQL version, or wrong DLL architecture. The PostgreSQL 18.6 x64 module, control file, and SQL script are present in the configured installation. The specific Windows loader failure remains unproven: no usable dependency-tracing tool or accessible Windows Application event log was available, and the previously documented `dynamic_library_path` override did not resolve the failure.

The host reports Docker Desktop as running, but this task's command environment cannot access either configured Docker named pipe. WSL reports `Wsl/E_ACCESSDENIED`. The restricted command environment also could not run the read-only PostgreSQL probe: its approval service stopped the action after reporting a usage limit. No migrations, coordinator starts, workflow submissions, service stops, or database changes were attempted in this pass.

## Gate 0 — safety and environment inventory

| Resource | Observed identity | Disposition |
|---|---|---|
| PostgreSQL Windows service | Service `postgresql-x64-18`, configured for `C:\Program Files\PostgreSQL\18\data`; PID 5704; listens on `0.0.0.0:5432`; service account `NT AUTHORITY\NetworkService` | Shared host service; untouched |
| Isolated M11 development cluster | PID 2728; PostgreSQL 18.6 executable; `target/agentrix-dev/postgres-data`; `127.0.0.1:5433` | Preserved; no restart or schema changes |
| Existing M11 test cluster | PID 13828; `C:\Users\Lenovo\Agentrix-test-postgres-m11`; `127.0.0.1:55432` | Preserved; not queried or modified |
| Historical coordinator | PID 15720; `target/m11_2-acceptance/debug/agentrix-coordinator.exe`; `127.0.0.1:8080` | Left running |
| Historical Studio API and Vite | PID 4232 on `127.0.0.1:8765`; PID 3908 on `127.0.0.1:5173` | Left running |
| Development target ports | `8081`, `8766`, `5174`, `6379`, and `6380` had no listener in the inspected listener snapshot | Not started |

The C: drive had approximately 77.44 GiB free. The development-only files `target/agentrix-dev/agentrix-dev.env`, `worker.env`, and `pgpass` exist, are ignored by Git, and have only the current user listed with `FullControl`. Their contents were not read or printed.

The PostgreSQL 18 installation is the only installation under `C:\Program Files\PostgreSQL`. The only pgvector files found were existing build artifacts under ignored `target/m11-final-acceptance-private/pgvector-v0.8.7/`; they are not installed into the server's PostgreSQL extension directories.

Docker CLI 29.9.2 and the `default` and `desktop-linux` contexts are installed; `desktop-linux` is selected. The user reports the engine is running. From this task's command environment, `docker info` first reported the Linux engine pipe missing and later returned `permission denied` for both `npipe:////./pipe/dockerDesktopLinuxEngine` and `npipe:////./pipe/docker_engine`. WSL status returned `Wsl/E_ACCESSDENIED`. These results establish an access/runtime boundary for this executor, not whether the host's Docker engine is healthy. No Docker containers or volumes were created or changed.

## Gate 1 — PL/pgSQL loader investigation

| Check | Result |
|---|---|
| `postgres --version` / `pg_config --version` | PostgreSQL 18.6 |
| `pg_config --pkglibdir` | `C:/PROGRA~1/POSTGR~1/18/lib` |
| `pg_config --sharedir` | `C:/PROGRA~1/POSTGR~1/18/share` |
| `plpgsql.dll` | Present at `C:\Program Files\PostgreSQL\18\lib\plpgsql.dll`; 197,120 bytes; file/product version 18.6; PE machine `0x8664` (x64) |
| PL/pgSQL extension metadata | `plpgsql.control` and `plpgsql--1.0.sql` exist under the configured `share\extension` directory |
| DLL permissions | File owner is `BUILTIN\Administrators`; `BUILTIN\Users` has `ReadAndExecute`; no ACL change was made |
| Dependency tracing | `dumpbin`, Dependencies, `sigcheck`, Procmon, and LLVM PE inspection tools were not available on PATH. A read-only audit found candidate files for the direct imports, but did not trace Windows loader resolution in the PostgreSQL process. |
| Windows event log | A filtered Application-log query failed with `Attempted to perform an unauthorized operation`. |

The existing development PostgreSQL log contains six prior `could not access file "plpgsql": No such file or directory` entries, including the migration's `CREATE FUNCTION agentrix_reject_workflow_event_mutation()` operation. No new migration or PL/pgSQL failure was induced in this pass. The prior M11.4.1 report records SQLSTATE `58P01`, a successful SQLx connection, zero successful SQLx migrations, and an explicit `dynamic_library_path` override that did not fix the load failure.

**Classification:** the module is not absent and its version/architecture match the server. An incorrect library path is not demonstrated. The file ACL does not show an obvious read restriction for ordinary users. A transitive dependency or other Windows loader issue remains possible but unproven. No system installation, PATH, ACL, or DLL was changed; no speculative repair was attempted.

## Gate results

| Gate | Result | Evidence / disposition |
|---|---|---|
| 0 — safety and environment | PASS with access limitations | Process identities, listeners, development secret metadata, available PostgreSQL installation, Docker, WSL, and disk space were inspected. Historical resources were not changed. |
| 1 — loader diagnosis | PARTIAL | Matching PostgreSQL 18.6 x64 module and extension files exist. The loader's underlying failure is not proven; event logs and dependency tracing are inaccessible/unavailable. |
| 2 — known-good isolated runtime | BLOCKED | Docker named pipes are inaccessible from this executor and WSL returns access denied. The only installed native PostgreSQL distribution is the runtime with the unresolved loader failure. No new runtime was installed or started. |
| 3 — PL/pgSQL function/trigger | NOT VERIFIED | The safe `psql` probe was not executed. The tool approval service reported its usage limit and explicitly did not execute the action. Existing M11.4.1 evidence records failure with `58P01`; no claim of a working PL/pgSQL runtime is made. |
| 4 — pgvector | NOT VERIFIED | Build artifacts exist only under ignored task-local storage. The extension was not installed, created, or exercised in a database. |
| 5 — migrations / SQLx bootstrap | NOT RUN | The PL/pgSQL gate has not passed. No migration was attempted and migration history was not changed. |
| 6–14 — coordinator, worker, BYOK, replay, recovery, Redis, Studio, benchmarks, regressions | NOT RUN | These gates depend on a validated database/runtime. The historical stack remains untouched. |
| Git commit/push | NOT RUN | No implementation changes were validated in this pass. This report and the runtime guide are documentation-only; commit/push is pending tool approval access. |

## Safe next action

The smallest unblock is an approved execution context that can access the host's Docker Desktop named pipe and the isolated development PostgreSQL endpoint, or restoration of this task's command approval access after the reported usage limit. Do not change Windows security settings, grant broad pipe ACLs, modify WSL configuration, alter the shared PostgreSQL service, or proceed to migrations/coordinator startup as a workaround.

Once the runtime is accessible, run the PL/pgSQL function and trigger probe against the isolated development database first. Only after both succeed should the operator proceed to pgvector validation, then Agentrix migrations, then coordinator startup. The current database has no successful Agentrix migrations according to the prior SQLx report; do not edit `_sqlx_migrations` manually.

## Independent acceptance gates

- **M11.4.2 local runtime acceptance:** PARTIAL; PL/pgSQL and dependent runtime gates remain unverified.
- **Security:** no secrets were printed or committed; the loader cause remains unresolved.
- **Hosted CI:** not assessed in this pass.
- **Production readiness:** not assessed.

## M11.4.3 follow-up — 2026-11-02

The environment blocker described above was resolved through the supported authorized Windows command path. Docker Desktop's engine was reachable from that context, so a separate PostgreSQL 18.6/pgvector 0.8.7 container was provisioned on `127.0.0.1:5433`. The native PostgreSQL loader issue was not repaired: its exact Windows loader cause remains unproven. No shared PostgreSQL installation, historical database, service, ACL, or Docker pipe permission was changed.

Against the isolated runtime, the app role successfully executed a temporary PL/pgSQL function and trigger inside a rolled-back transaction; `plpgsql` 1.0 and `vector` 0.8.7 were available, and SQLx migrations 1–19 completed. The coordinator and authenticated Python worker started on the M11 development endpoints. BYOK execution, strict replay, lost-ack recovery, worker-crash recovery, Redis outage fallback, concurrency benchmarks, and local regression checks were completed. The full evidence and limitations are recorded in [M11.4.3 execution environment acceptance](M11_4_3_EXECUTION_ENVIRONMENT_ACCEPTANCE.md).

The original PARTIAL PASS above remains an accurate record of the 2026-11-01 inspection; the follow-up supersedes its runtime-gate status. Release security, hosted CI, and production readiness remain independent and are not asserted as accepted.
