# M11.4 Isolated Runtime Acceptance

**Assessment:** 2026-11-01  
**Verdict:** PARTIAL PASS — isolated PostgreSQL bootstrap started; coordinator runtime and dependent gates blocked.

## Isolation and preservation

- Starting revision: `9b83db252d23106740ebae3b0f639a095eecee16` on `main`, matching `origin/main`; worktree was clean.
- Historical coordinator PID 15720 on port 8080, Studio API PID 4232 on 8765, Studio PID 3908 on 5173, and historical/test PostgreSQL on 55432 were observed and left running.
- Another PostgreSQL listener exists on port 5432 under PID 5704. Its executable/arguments were unavailable; it was not touched.
- Historical execution IDs retained as reference only: execution `662949a8-dafd-4ecf-92e1-ece7f9b93e1a`, original attempt `7b143315-e412-4c93-ac60-236c91391468`, replacement attempt `c8ae0534-7c79-4e37-b41b-b8f31f0d78fc`.
- Docker Desktop engine is unavailable. No container or volume was created, stopped, or removed.
- C: had 87,286,845,440 bytes free at initial inspection.

All development database data and development secrets created in this attempt are under ignored `target/agentrix-dev/`. The directory and generated config files have current-user-only ACLs. The repository `.env` was not overwritten. No secret values are recorded here.

## Gate results

| Gate | Result | Evidence |
|---|---|---|
| 0 — Preservation/inventory | PASS | Historical PIDs/ports and DB data directories identified where available; no historical resource modified. |
| 1 — Isolated runtime design | PARTIAL | Ports 8081, 8766, 5174, 5433, and 6380 were free at discovery. Docker engine unavailable. |
| 2 — Development credentials | PARTIAL | Fresh PostgreSQL/app, worker, and vault secrets generated only under ignored dev target. Operator bootstrap did not complete. |
| 3 — PostgreSQL/pgvector | PARTIAL | PostgreSQL 18 cluster under `target/agentrix-dev/postgres-data` started on loopback port 5433; `agentrix_dev` DB and `agentrix_app` least-privilege role were created; SCRAM authentication verified with `psql`. pgvector creation failed: PostgreSQL reported the extension was not available at a system-visible path. No protected system files were changed. |
| 4 — Redis | BLOCKED | Redis executable and Docker engine unavailable; no port 6380 service started. |
| 5 — Latest coordinator | BLOCKED | `cargo build --target-dir target/m11_3-acceptance -p agentrix-coordinator` passed. Operator setup using the isolated coordinator binary failed while connecting through the configured SQLx database URL; coordinator was not started. No bind on 8081. |
| 6 — Workers | NOT RUN | No dev coordinator; no worker started. |
| 7 — Studio/API | NOT RUN | No dev coordinator, and development Studio endpoints 8766/5174 remain unstarted. |
| 8 — BYOK execution | NOT RUN | No execution submitted; no provider request. |
| 9 — Strict replay | NOT RUN | No source execution to replay. |
| 10 — Crash recovery | NOT RUN | No development workflow submitted. |
| 11 — Benchmarks | NOT RUN | Coordinator/worker pool unavailable. No latency or throughput figures are claimed. |
| 12 — Restart durability | NOT RUN | Coordinator/vault bootstrap incomplete. PostgreSQL restart durability not yet tested. |
| 13 — Tooling | NOT IMPLEMENTED | No reproducible setup/start/stop scripts were added in this pass. |
| 14 — Regression | NOT RUN | No regression suite was rerun while coordinator bootstrap was blocked. |

### PostgreSQL details

The isolated cluster was initialized with PostgreSQL 18.6 binaries from the installed PostgreSQL distribution, using data directory `target/agentrix-dev/postgres-data`, loopback binding, and port 5433. A temporary loopback-only trust entry was used during bootstrap and then removed; SCRAM was restored and reloaded. A subsequent `psql` connection succeeded as `agentrix_app` to database `agentrix_dev` on port 5433. Development credentials are not included here.

The local pgvector 0.8.7 files exist under ignored prior acceptance artifacts. A database-level path attempt did not make `CREATE EXTENSION vector` succeed. The artifact was not copied into `C:\Program Files\PostgreSQL\18`, and system ACLs were not changed. Vector insert/search/index and RAG integration remain unverified.

The coordinator build completed using the existing `target/m11_3-acceptance` Cargo target. The binary's `operator-credential setup` command did not complete against the new DB URL. Although the application role connects with `psql` via the private password file, the Rust command's SQLx connection has not been diagnosed sufficiently. No default/trust fallback remains configured; the isolated PostgreSQL `pg_hba.conf` was restored to SCRAM.

## Required follow-up

1. Diagnose SQLx connection URL/password encoding against the isolated PostgreSQL cluster without displaying credentials.
2. Verify SQLx migrations and complete fresh M7 operator setup, capturing the one-time token only into the private dev config.
3. Enable pgvector in the isolated cluster using a supported user-local PostgreSQL extension installation path, then verify vector/index/retrieval operations.
4. Provide or install an approved isolated Redis runtime; then test wakeup and PostgreSQL polling fallback.
5. Start and verify coordinator 8081, dedicated authenticated worker, Studio API 8766 and Studio 5174.
6. Execute development-only BYOK, replay, operator recovery, and 1/5/10 concurrency benchmarks before running broad regressions.

No historical runtime was restarted. No paid inference, external provider request, database deletion, Docker operation, commit, or push is represented as completed by this report.
