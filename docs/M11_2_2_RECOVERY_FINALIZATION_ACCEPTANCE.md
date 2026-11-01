# M11.2.2 Recovery Finalization Acceptance

**Verdict: PASS for the recovery-finalization acceptance scope.** The authorized replacement attempt completed and finalized the workflow transactionally while the original ambiguous attempt remained recorded. This report covers the local synthetic provider only; no paid inference was made.

## Scope and environment

- Repository: `C:\Users\Lenovo\Desktop\Agentrix`, branch `main`, ahead of `origin/main` by 9 commits at verification time.
- Coordinator: current-source executable `target/m11_2-acceptance/debug/agentrix-coordinator.exe`, PID 15720, listening on `127.0.0.1:8080`.
- Studio: `http://127.0.0.1:5173`; Studio API: `http://127.0.0.1:8765`.
- Final live checks: `/health/live` returned `live`, `/health/ready` returned `ready`; the authenticated worker endpoint reported `available=true`, generation 12; the Studio execution route returned HTTP 200.
- PostgreSQL test database: `agentrix_test_m11`, PostgreSQL 18.6 on `127.0.0.1:55432`; runtime acceptance data was isolated in schema `m11_final_acceptance_20261031_2202`. This is distinct from the active application database/schema. Test migrations and queries were restricted to the isolated database/schema.
- Redis/pgvector were not acceptance prerequisites for this recovery-finalization fix and were not changed.
- Synthetic provider: loopback endpoint on `127.0.0.1:18768`; its persistent counter and request log were held under ignored `target/m11-final-acceptance-private/` files.

## Transactional behavior

`complete_remote_step` now checks, within the completion transaction, that the worker identity, registration generation, attempt, and fencing token are current; that the specific current inference attempt is durably `SUCCEEDED`; and that the submitted output matches the sanitized result stored for that attempt. Only then does it resolve the matching external-operation record to `CONFIRMED_APPLIED` and complete the step. It records the successful retry attempt as the operation's last attempt and retains the prior ambiguous attempt and its events. It does not globally ignore `UNKNOWN` operations or relax fencing for other attempts.

The PostgreSQL regression `ambiguous_inference_recovery_is_owner_scoped_versioned_and_audited` verifies the authorized retry finalizes the step/run, preserves the first attempt as `OUTCOME_UNKNOWN`, stores both attempts, rejects a stale decision, and exposes the expected audit history.

## Live local recovery execution

Fresh browser-created execution: **`662949a8-dafd-4ecf-92e1-ece7f9b93e1a`**.

| Evidence | Result |
|---|---|
| Authenticated worker | Dedicated worker `13720560-4485-4ed7-a96d-f8f87b134c19`; generation 11 handled the first attempt, generation 12 handled the explicitly authorized retry. |
| First provider request | `local-provider-request-1`; provider counter became 1 and the provider wrote its acceptance marker before the Python worker was terminated. |
| Recovery before operator action | The original attempt became `OUTCOME_UNKNOWN` (`7b143315-e412-4c93-ac60-236c91391468`); counter remained 1 through worker restart and lease recovery. |
| Operator decision | Studio sent `authorize_retry`; persisted reason: “Explicit operator approval for a new local fixture request after reviewing the preserved ambiguous attempt.” The API returned HTTP 200. The retry authorization was consumed once. |
| Replacement attempt | Inference attempt `c8ae0534-7c79-4e37-b41b-b8f31f0d78fc`, step attempt `9a60dfd1-f2c8-42a8-b890-ca289fefa435`; distinct from the original. It reached `SUCCEEDED` with request ID `local-provider-request-2`. |
| Independent request counter | 1 before operator authorization; 2 after the authorized retry. Request log contains exactly two records. No request was added by automatic recovery. |
| Workflow and outputs | Run `COMPLETED`; all four steps are `COMPLETED`. The persisted LLM step output is `Agentrix coordinates and observes AI workflow execution.` The Workflow Output step persisted the same result. |
| Original attempt | Remains `OUTCOME_UNKNOWN`, with its original `lease_expired` classification and dispatch events intact. |

The database's external-operation record is `CONFIRMED_APPLIED`, names the successful replacement inference attempt, and records `authorized_inference_retry_succeeded`. Its event history includes `recovery_authorized`, `retry_authorization_consumed`, then the replacement attempt's prepared/reserved/dispatched/succeeded events. The original step attempt remains `AMBIGUOUS`; the replacement step attempt is `SUCCEEDED` under the newer fencing generation. No rows were edited manually.

## Browser evidence

Playwright ran against the actual Studio and coordinator. The recovery UI test checks that unauthenticated recovery receives HTTP 401, unlocks the local operator session, displays the preserved `OUTCOME_UNKNOWN` attempt and sanitized provider/model metadata, displays the persisted action/reason, confirms the completed workflow output, reloads the page, and confirms history remains visible. Final verification passed: **1 passed**. The provider counter was **2 before the post-completion recheck and 2 afterward**.

Screenshots are retained locally (ignored test evidence):

- `target/m11-final-acceptance-private/m1122-final-evidence/m1122-ambiguous-recovery.png`
- `target/m11-final-acceptance-private/m1122-final-evidence/m1122-recovered-completed.png`

The initial browser wait for a fresh recovery run expired at 180 seconds just before the asynchronous worker completion became visible in PostgreSQL. The execution subsequently completed without another operator action or provider request. The test was rerun against that persisted completed execution and passed. The current acceptance test therefore verifies the real persisted recovery state and refresh behavior; the initial timeout is retained here rather than represented as a passing run.

## Commands and checks

The focused test binary was run directly because Cargo attempted to replace the live coordinator executable and Windows denied access while it was in use. This did not require stopping or replacing the running service. A Cargo test rebuild was not treated as a test result; the compiled integration-test binary itself was executed against PostgreSQL.

```powershell
$env:AGENTRIX_TEST_DATABASE_URL = 'postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_m11'
& 'target/m11_2-acceptance/debug/deps/postgres_integration-6a8d2a204ef6e0f1.exe' ambiguous_inference_recovery_is_owner_scoped_versioned_and_audited --exact --nocapture
& 'target/m11_2-acceptance/debug/deps/postgres_integration-6a8d2a204ef6e0f1.exe' --nocapture
& 'target/m11_2-acceptance/debug/deps/agentrix_coordinator-ed896cdcb80c6190.exe' --nocapture
```

Results:

- Focused PostgreSQL transaction regression: **1 passed, 0 failed**.
- Full PostgreSQL integration suite: **35 passed, 0 failed**.
- Coordinator unit tests: **58 passed, 0 failed**.
- Focused Python worker/provider tests: **11 passed, 0 failed** (`tests/test_worker_runtime.py` and `tests/test_m11_local_openai_server.py`). One earlier combined invocation had a transient Windows loopback reset in the bad-credential fixture; that case passed alone and the complete focused set passed on rerun.
- Frontend tests: **282 passed, 34 files**.
- Playwright recovery verification: **1 passed** against the real local stack. A prior fresh-run browser wait timed out before the durable run completed, as noted above.
- `cargo fmt --all -- --check`: passed.
- Rust Clippy for coordinator/all targets with warnings denied: passed earlier in this verification session before the final frontend-only edits.
- Frontend `npm run lint`: passed.
- Frontend `npm run build` (includes typecheck): passed.
- `git diff --check`: passed; Git emitted only line-ending normalization warnings for Windows.

## Local changes

The work was kept local; no push was performed. Secret values, runtime credentials, database files, and generated browser output remain in ignored local state; the acceptance report contains no secret material.

## Limitations

- The provider proof uses a deterministic loopback fixture, not a hosted provider.
- The full Python suite was not rerun for this focused finalization check; the focused worker/provider suite passed.
- A first fresh-run browser completion assertion hit its timeout before the worker completed asynchronously. The same persisted execution was then verified in a successful browser run after completion; the timeout is documented above.
- This report does not claim overall M11.2 infrastructure readiness for Redis, pgvector, or performance benchmarks.
