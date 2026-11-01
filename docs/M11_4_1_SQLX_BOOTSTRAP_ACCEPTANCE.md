# M11.4.1 SQLx Bootstrap Acceptance

**Assessment date:** 2026-11-01
**Verdict:** PARTIAL PASS — the SQLx failure is diagnosed; coordinator activation is blocked by the isolated PostgreSQL runtime's PL/pgSQL loader failure.

## Scope and preservation

- Starting revision: `f59e7d9420d4c28ff5e6627d9f23698e7d995900` on `main`, matching `origin/main`; worktree was clean before this report.
- The historical coordinator PID 15720 continued to own `127.0.0.1:8080`. It was not stopped or restarted. Historical Studio/API ports 5173/8765 were not targeted.
- The isolated cluster is `target/agentrix-dev/postgres-data`, database `agentrix_dev`, role `agentrix_app`, bound to `127.0.0.1:5433`. The active PostgreSQL 18.6 process was PID 2728 after the controlled restart. The latest coordinator binary remains at `target/m11_3-acceptance/debug/agentrix-coordinator.exe`; no process owned port 8081 at final inspection.
- The coordinator connection URL, worker token, vault key, and PostgreSQL password remain in ignored files under `target/agentrix-dev/`. `git check-ignore` confirmed `agentrix-dev.env`, `worker.env`, and `pgpass` are ignored. The development app password was rotated and authenticated successfully after a diagnostic output handling error; no credential value is included here.
- The isolated database identity was checked through PostgreSQL itself: `current_user=agentrix_app`, `current_database=agentrix_dev`, `current_schema=public`. The historical database was not used for migrations or administration.

## SQLx failure and demonstrated cause

The coordinator's `operator-credential setup` command reported only:

```text
Error: apply PostgreSQL migrations
Caused by:
    database migration failed
```

A temporary SQLx diagnostic probe (removed after use) captured the underlying error while running the embedded migrator:

| Field | Observed value |
|---|---|
| Startup stage | Migration execution |
| SQLx category | Database |
| Migration | Version 1, `0001_workflow_state.sql` |
| SQLSTATE | `58P01` (`undefined_file`) |
| PostgreSQL message | `could not access file "plpgsql": No such file or directory` |
| Relation/column/constraint | None reported; the failed operation is a procedural-language handler load, not a missing relation or column |
| Role/schema/search path | `agentrix_app`; current schema `public`; search path `"$user", public` |
| Connection target | `127.0.0.1:5433`, database `agentrix_dev` |

The migration's PL/pgSQL trigger function is the failing operation:

```sql
CREATE FUNCTION agentrix_reject_workflow_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
...
```

The PostgreSQL log recorded the complete migration batch and the same server error. An isolated transaction that created a minimal PL/pgSQL trigger function reproduced SQLSTATE `58P01`, then rolled back. The SQLx migrator had created `_sqlx_migrations` but recorded zero successful migrations; no Agentrix tables were left partially applied.

### Root-cause conclusion

SQLx can connect to the isolated database. The first embedded migration fails when PostgreSQL tries to load the registered `plpgsql` handler. This is a PostgreSQL runtime/module-loading failure, not a missing Agentrix migration, SQLx URL authentication failure, database/schema permission failure, or PostgreSQL 18 SQL syntax incompatibility.

The `plpgsql` extension is registered in `agentrix_dev` (version `1.0`), its handler points to `$libdir/plpgsql`, and the matching x64 PostgreSQL 18.6 `plpgsql.dll` and control file exist under the installed PostgreSQL 18 directory. The isolated app role has database and `public` schema create privileges. Restarting only the isolated cluster with an explicit `dynamic_library_path` pointing at the installed PostgreSQL library directory did **not** resolve the load error. Therefore the more specific Windows loader cause is not proven; possible causes such as a module dependency or PostgreSQL installation/runtime mismatch must not be presented as established facts.

The next repair requires diagnosing or repairing the shared PostgreSQL 18 installation/runtime. That installation is also used by other local PostgreSQL processes, and changing protected system binaries or ACLs could affect unrelated/historical services. No such system-level change was made. This is the genuine blocker to safely completing coordinator activation in this environment.

## Gate results

| Gate | Result | Evidence |
|---|---|---|
| 0 — Environment/safety | PASS | Dev database target verified; historical PID 15720 remained on 8080; dev PostgreSQL PID 2728 owns 5433; port 8081 had no listener. Dev credentials are ignored. |
| 1 — Capture SQLx error | PASS | SQLx diagnostic probe captured stage, migration version, category, SQLSTATE, and PostgreSQL message without printing credentials. |
| 2 — Schema/migration audit | PARTIAL | `_sqlx_migrations` exists with zero successful versions; app role and `public` privileges verified. Migration application is blocked by PL/pgSQL loading. |
| 3 — Bootstrap repair | BLOCKED | No coordinator source defect demonstrated. Runtime cannot load its registered PL/pgSQL module; protected shared-install repair would require a separate operator decision. |
| 4 — Coordinator activation | BLOCKED | Latest coordinator binary is present, but operator setup cannot apply migrations; coordinator is not listening on 8081. |
| 5 — Python worker | NOT RUN | No development coordinator to authenticate to. |
| 6 — Four-node workflow | NOT RUN | Coordinator/worker runtime unavailable; no provider fixture request occurred. |
| 7 — Strict replay | NOT RUN | No successful development execution exists to replay. |
| 8 — Regression | PARTIAL | Rust formatting and coordinator library tests passed (details below). PostgreSQL integration, worker, vault, and authorization integration tests were not run against this blocked DB. |
| 9 — pgvector/Redis | BLOCKED | `vector` is not installed in the isolated cluster; Redis and Docker engine remain unavailable. These were not allowed to delay SQLx diagnosis. |
| 10 — Restart durability | NOT RUN | Coordinator and worker were not started. PostgreSQL alone restarted cleanly; migration state remained empty. |
| 11 — Documentation | PASS | This report records the exact evidence and blockers. |
| 12 — Commit/push | DOCS-ONLY | The request authorizes a docs-only commit/push while runtime gates are blocked; final remote synchronization is reported with the commit evidence. |

## Verification executed

| Command/check | Result |
|---|---|
| `cargo fmt --all -- --check` | Passed |
| `cargo test --target-dir target/m11_3-acceptance -p agentrix-coordinator --lib` | 58 passed, 0 failed, 0 ignored |
| Temporary SQLx migration diagnostic against `agentrix_dev` | Diagnostic failed as expected and captured migration 1 / SQLSTATE `58P01`; temporary test source was removed |
| PostgreSQL SCRAM connection as `agentrix_app` to `agentrix_dev` | Passed; development password rotated and revalidated |
| Transaction-only PL/pgSQL function creation | Failed with `58P01`; transaction did not persist the probe function |
| `git check-ignore target/agentrix-dev/{agentrix-dev.env,worker.env,pgpass}` | All three ignored |
| Coordinator / worker / BYOK / replay / Redis / pgvector integration | Not run; blocked as above |

## Remaining operator action

Repair or provide an isolated PostgreSQL 18 runtime whose PL/pgSQL handler can load. Before altering the shared PostgreSQL installation, confirm that the repair will not interrupt the historical coordinator/database. After that prerequisite, rerun the embedded migrations first, then continue the authenticated worker, workflow, replay, recovery, and restart gates. Redis and pgvector remain separate prerequisites for their respective gates.

No coordinator source fix, schema workaround, superuser grant, authentication bypass, historical service restart, or inference call was performed. Git synchronization is reported in the session handoff.
