# M11.2.1 Worker Authentication & Crash Recovery Acceptance

**Verdict: PARTIAL PASS.** The live loopback provider accepted exactly one request before a controlled worker termination. The request remained `OUTCOME_UNKNOWN` across worker restart/lease recovery and was not automatically dispatched again. An explicitly authorized second request was accepted and its inference record reached `SUCCEEDED`, but the coordinator rejected the worker completion because the external-operation row remained `UNKNOWN`. A transactional fix and PostgreSQL regression test are implemented, but that regression could not be run against PostgreSQL and the fix has not been activated in the running coordinator.

No paid provider was called. Historical execution data was not reset or edited.

## Runtime and worker authentication

| Component | Observed state |
| --- | --- |
| Studio | `http://127.0.0.1:5173`, listening |
| Coordinator | `http://127.0.0.1:8080`, `/health/ready` returned HTTP 200 `ready` |
| Studio API | `http://127.0.0.1:8765`, listening; the generic `/health` path was not a valid health probe |
| PostgreSQL 18 | Windows service running; loopback ports 5432 and 55432 accepted connections |
| Local provider fixture | `http://127.0.0.1:18766`, listening during the crash test |
| Redis | Port 6379 not listening; not part of this critical gate |

The coordinator process was PID 15036, running `target/debug/agentrix-coordinator.exe` since 14:27 on Nov 1. It predates the source fix in this report. It was left running because it owns the shared `target/debug/agentrix-coordinator.exe` path and its database launch configuration was not available in the current shell.

Worker authentication root cause: the running worker used the legacy shared worker-group token. That token is accepted for basic worker registration/claim behavior, but the coordinator deliberately rejects it for credential-envelope and inference operations that require a dedicated worker identity. I provisioned a per-worker token using `AGENTRIX_WORKER_AUTH_TOKENS_JSON`; the private token file remains under the ignored `target/m11-final-acceptance-private` directory with a restrictive ACL. No token value is included here.

Observed evidence:

- An authenticated operator query to `/v1/console/workers` returned HTTP 200 and listed Python worker `13720560-4485-4ed7-a96d-f8f87b134c19`, generation 8, status `ACTIVE`, with a live lease expiring at 09:40:12 UTC (the query was at 09:39:44 UTC).
- A request using an invalid worker token was rejected with HTTP 401.
- The authenticated worker claimed the explicitly authorized retry attempt and resolved its saved encrypted credential through the normal worker path. The loopback provider accepted that request.
- The coordinator's unauthenticated inference-list and recovery-route probes returned HTTP 401, confirming the routes are registered and authentication is enforced.

The claim-error detail in the Python worker now includes the HTTP status and a strictly sanitized coordinator error code. A focused test covers the 409 `inference_recovery_required` response without exposing response text or credential data.

## Recovery execution diagnosis

The earlier execution `221994df-5a82-4310-a707-0392aba430d7` failed with `provider_model_not_found` before provider acceptance. It is not crash-after-acceptance evidence and was not reset.

The controlled crash execution was `a0cecad6-93a0-4061-9049-445130f7e560`.

| Evidence | Value |
| --- | --- |
| First worker attempt | `58bbcfc9-446e-4e20-b01f-7f4ab87f414f` |
| Inference record | `7617b2df-9ac4-4d7d-90c5-414356e08792` |
| State after worker termination and lease expiry | `OUTCOME_UNKNOWN` / `NEEDS_ATTENTION` |
| Provider request accepted before crash | `local-provider-request-1` |
| Provider request counter at ambiguity | 1 |
| Counter after worker restart and lease recovery, before operator action | 1 |
| Retry audit | `authorize_retry`, operator reason persisted |
| New attempt | `d66df776-527b-474a-a77b-29233dbb9e94` |
| New inference record | `71d39ed3-3a24-4e3c-8a2d-847a9c644a76` |
| Counter after explicit retry | 2 |
| New inference result | `SUCCEEDED`, request ID `local-provider-request-2` |

The independent provider log contains exactly two authenticated requests, both using `agentrix-local-openai-v1`: request 1 before the controlled crash and request 2 after the operator retry. The counter remained at 1 throughout worker restart and lease recovery, and increased to 2 only after the audited retry authorization.

The counter is maintained by the independent loopback provider, which wrote a durable request log and an accepted-request marker before pausing. The first provider request was accepted before the worker process was terminated. Worker restart and lease expiry did not increase the count. Only after the operator's authenticated `authorize_retry` action did the count increase from 1 to 2.

The authorized provider request then succeeded, but the workflow did not complete. The worker result endpoint returned 409 `external_operation_conflict`: the original ambiguous `workflow_external_operations` row was still `UNKNOWN`. Lease recovery later marked the new step attempt abandoned and the workflow failed. This history remains intact.

## Fix implemented, pending integration verification

`complete_remote_step` now resolves an `UNKNOWN` external operation only when all of these are true in the same transaction:

1. The current remote worker registration and fencing claim are valid.
2. The current attempt has a durable `workflow_inference_attempts` row in `SUCCEEDED`.
3. The submitted output exactly matches that attempt's persisted sanitized result.

The operation is then marked `CONFIRMED_APPLIED`, with the authorized retry attempt and inference ID recorded in appended evidence. The original inference attempt and append-only audit events remain unchanged. A worker result by itself cannot resolve the ambiguous operation.

The PostgreSQL regression test now covers explicit retry consumption, durable inference success, fenced result completion, preservation of the original `OUTCOME_UNKNOWN` row, and confirmation of the external operation. Migration `0019_retry_authorization_consumed_event.sql` allows the append-only `retry_authorization_consumed` audit event.

## Provider model compatibility

The fixture expects `AGENTRIX_TEST_MODEL_ID`. The earlier launch supplied a different variable name, so the fixture rejected the model before treating the request as accepted. The fixture and browser acceptance now use the single configured model identifier `agentrix-local-openai-v1`; authenticated unknown models return 404 and are counted/logged without logging prompts or authorization headers.

The loopback provider test suite verifies correct model acceptance and rejection, credential rejection, sanitized request logs, request counting, dropped responses, and the controlled acceptance pause. Combined focused Python command result: **7 passed**.

## Tests and verification

Executed:

| Command | Result |
| --- | --- |
| `cargo check -p agentrix-coordinator --offline` with `AWS_LC_SYS_NO_ASM=1`, `CARGO_INCREMENTAL=0` | Passed |
| `cargo fmt --all` | Passed |
| `cargo fmt --all -- --check` | Passed after formatting |
| `cargo clippy --target-dir target/m11_2-acceptance -p agentrix-coordinator --all-targets -- -D warnings` | Passed |
| `cargo test --target-dir target/m11_2-acceptance -p agentrix-coordinator --lib` | 58 passed, 0 failed |
| `cargo test --target-dir target/m11_2-acceptance -p agentrix-coordinator --test postgres_integration --no-run` | Passed; test binary compiled |
| `.venv\Scripts\python.exe -m pytest tests/test_worker_runtime.py::test_worker_reports_sanitized_claim_rejection_code tests/test_m11_local_openai_server.py -q --basetemp=target/m11-final-acceptance-private/pytest-m1121-focused` | 7 passed |
| `npm run typecheck` (from `web`) | Passed |
| `web/node_modules/.bin/playwright.cmd test e2e/m1121-worker-crash-recovery.spec.ts --list` | 1 test discovered; this lists/compiles the spec but does not execute it |
| Ruff check, Ruff format check, and mypy for the changed Python paths / SDK source | Passed after correcting import ordering |
| `git diff --check` | Passed; Git reported only line-ending normalization warnings |

The PostgreSQL test itself was attempted and stopped at the test harness safety guard because `AGENTRIX_TEST_DATABASE_URL` was absent. The harness requires an explicitly named isolated `agentrix_test[_suffix]` database. I did not guess credentials or point it at the active application database. The shared-target test build also correctly refused to replace the executable locked by the running coordinator; the existing `target/m11_2-acceptance` target was used for compilation and unit tests.

The M11.2.1 Playwright recovery test was attempted against the live stack before the completion fix. It verified the crash state and operator action but failed when the execution remained incomplete after the coordinator's 409 conflict. It has not been rerun against a coordinator built from this source. The live browser currently shows execution `a0cecad6-93a0-4061-9049-445130f7e560` as `FAILED`, with “Recovery status is unavailable from the coordinator.” The screenshot was captured in a fresh browser context without the local operator session, so that message may reflect authentication as well as the stale running binary; it is not evidence that the registered route is missing.

## Browser artifacts

- Current persisted failure page: `target/m11-final-acceptance-private/evidence/m1121-crash-execution-current.png`
- Earlier M11.2 operator audit screenshot: `target/m11-final-acceptance-private/evidence/m112-recovery-audit.png`
- Earlier successful BYOK page screenshots: `target/m11-final-acceptance-private/evidence/m11-byok-validated.png` and `m11-byok-completed.png`

The screenshot for this run shows the actual saved execution and its failure state. It does not represent a successful recovery.

## Remaining acceptance blockers

1. Set `AGENTRIX_TEST_DATABASE_URL` to the existing isolated test database using its established protected local configuration, then run the focused PostgreSQL test and the full integration suite.
2. Build and activate the coordinator from the current source. Preserve the currently running process until its exact configuration is available for a controlled restart.
3. Re-run the accepted-request crash and authenticated recovery journey against that updated coordinator. Verify the workflow completes after the newly authorized retry and that the browser displays the persisted result.
4. Run the focused browser test and capture a Playwright trace for the successful recovery.

M11.2.1 is **not accepted** until the PostgreSQL regression passes and the updated coordinator completes the browser recovery journey. No commit or push was created.
