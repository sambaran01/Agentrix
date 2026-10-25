# M4.6.1 Task List

- [x] Inspect current test entry points, shared PostgreSQL runner, and retained liveness evidence.
- [x] Dispatch and review five independent workstreams: process faults, PostgreSQL reliability, liveness, performance, and security.
- [x] Add deterministic real-process fault coverage for registration, claim, lease, result, diagnostics, coordinator restart, worker termination, and database-session interruption (8/8 pass).
- [x] Add PostgreSQL pool-acquire, query-timeout, row-lock, deadlock, rollback/retry, and reconnection coverage (6/6 pass).
- [x] Identify the earlier liveness assertion; reproduce worker registration expiry, isolate heartbeat sequence gaps and the fatal-heartbeat clean-exit path, and add deterministic regressions for both.
- [x] Measure controlled 300-workflow scaling profiles across client concurrency, Python process count, and per-worker task concurrency; document harness-supported limits.
- [x] Repeat the final combined suite 30 standard, 10 below-normal-priority, and 10 injected-delay times (all pass); preserve the three exploratory below-normal failures and first delayed-batch failure from before the heartbeat fixes.
- [x] Verify bounded telemetry shutdown for healthy, unreachable, and disconnected receivers, including an independent worker child process.
- [x] Run security negative/redaction tests and locked audit; preserve Chroma blocker. Audit exits 1 with eight findings over four unique Chroma IDs and no fixes.
- [x] Run complete Rust/Python regression plus explicit process, fault, PostgreSQL, telemetry, and security suites. Rust default workspace: 142 passed/10 ignored; all 10 ignored process cases explicitly passed. Python: 415 passed/0 skipped.
- [x] Update acceptance, testing, execution, security, decisions, and roadmap docs from verified evidence; mark M4.6 technically accepted locally while keeping release-security blocked.
- [x] Re-run `git diff --check` after documentation edits and complete final primary review.

## Final execution facts

- Disposable PostgreSQL 18.6 with pgvector 0.8.7 was used. The host PostgreSQL service was not changed; the runner removes its container and task-created credential on exit.
- `uv audit --locked` exited 1. Release-security approval remains blocked, hosted CI is unverified, and production readiness was not assessed.
- The benchmark shows throughput sensitivity to Python worker capacity, but closed-loop client pacing, diagnostics-on-only scaling variants, fixed polling, fixed pool size, and unavailable CPU/RSS prevent a platform-wide root-cause claim.
- Final liveness evidence: 30 standard, 10 below-normal-priority, 10 delayed runs pass after the heartbeat fixes; exploratory pre-fix failures remain in ignored `target/distributed/m46-liveness/` logs.
- No commit, push, M5 work, or production-readiness claim is part of this task.
