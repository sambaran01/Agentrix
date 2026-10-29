# M10 distributed correctness and chaos acceptance

## Scope and trust model

This workstream exercises real coordinator processes against a fresh PostgreSQL
schema in a loopback `agentrix_test[_suffix]` database. It creates authenticated
approval requests for the local pure `json.identity` handler, restarts the
coordinator while one request is pending, verifies persisted state and history,
then checks cancellation, an approval/cancel race, and repeated delivery of the
same approval decision. The runner owns and drops only its uniquely named
schema and stops only coordinator processes it starts.

The scenarios create no provider or external network effect. A pending workflow
must have no attempt or external-operation row. The repeated-decision scenario
allows one local pure-handler attempt and requires no external-operation row.
PostgreSQL remains authoritative. Redis outage/restart, active-worker crash
boundaries, retry behavior, and provider effects are outside this runner and
remain not tested here. Earlier RC1/M6 evidence is not relabeled as M10
evidence.

The loopback trust boundary remains the documented single-operator model. This
harness provisions its operator credential only in the disposable schema. It
does not test tenant isolation, arbitrary handler sandboxing, or production
deployment.

## Runner behavior

The bounded runner `scripts/run_m10_chaos.py`:

1. Requires an explicit coordinator binary and a loopback PostgreSQL URL whose
   database is named `agentrix_test` or `agentrix_test_*`.
2. Creates a unique `agentrix_m10_chaos_<run>` schema and starts a coordinator
   with PostgreSQL persistence and the local built-in execution pool. It does
   not configure Redis or cloud/provider environment variables.
3. Provisions an operator credential in that schema, keeping the raw value in
   process memory and redacting it from coordinator logs.
4. Creates a protected workflow and waits at most 20 seconds for
   `WAITING_APPROVAL`. It requires `PENDING`, undispatched, zero attempts, and
   zero external-operation rows.
5. Terminates only its first coordinator process, starts a replacement on the
   same random loopback port, and waits at most 30 seconds for readiness. It
   requires workflow, approval, approval history, and workflow events to match
   pre-restart evidence, with zero attempts/effects.
6. Cancels that workflow and requires terminal workflow/step cancellation,
   approval supersession, one cancellation event per workflow and step,
   contiguous event sequence numbers, and still zero attempts/effects.
7. Sends approval and cancellation concurrently for a second pending workflow.
   It accepts serialized HTTP outcomes but requires a consistent terminal
   workflow/step, at most one attempt, and no external-operation row. A
   superseded approval must remain undispatched with zero attempts.
8. Submits the same decision ID twice for a third workflow. Responses must
   match, the approval audit must contain one `APPROVED` event, and the local
   pure handler must finish with exactly one attempt and no external operation.
9. Stops both owned coordinator processes and drops only the unique schema. The
   JSON evidence retains sanitized IDs, statuses, histories, counts,
   recovery/cancellation durations, binary hash, and cleanup outcome.

`FAIL` means an assertion or owned-process lifecycle step failed. A failed run
is not converted to a pass because the service later recovers. A missing binary,
unavailable isolated database, or inaccessible loopback is reported as
`BLOCKED`, not a product result.

## Evidence

| Scenario | Status | Evidence |
| --- | --- | --- |
| Pending approval survives coordinator restart without new events or attempt allocation | PASS | Run `0d94672b37c3`; the same 4 workflow events and 1 approval event remained after restart, with 0 attempts and 0 external operations. Readiness recovery: 297 ms. |
| Cancellation after restart persists terminal state, supersedes approval, and leaves no attempts/effects | PASS | Run `0d94672b37c3`; workflow and step `CANCELLED`, approval `SUPERSEDED`, six contiguous workflow events, two approval events, 0 attempts and 0 external operations. Cancellation/readback: 172 ms. |
| Concurrent approve/cancel leaves terminal, nonduplicated state | PASS | Run `0d94672b37c3`; approve returned 409 and cancel returned 200. Workflow/step `CANCELLED`, approval `SUPERSEDED`, 0 attempts and 0 external operations. Race duration: 766 ms. |
| Repeated identical approval decision replays safely | PASS | Run `0d94672b37c3`; responses matched, one `APPROVED` audit event, workflow/step `COMPLETED`, one local pure-handler attempt and 0 external operations. |
| Redis outage/restart or Redis authority | NOT TESTED | Redis is intentionally not configured in this scenario. PostgreSQL remains authoritative. |
| External side-effect duplication | NOT APPLICABLE | No provider was configured and no external operation was persisted. This does not establish exactly-once behavior for external effects. |

The tested executable SHA-256 was
`8e53a40b707ede41efdaf968bee6228056196d68854069170ee154044e899528`. The
sanitized report is `target/m10-chaos/restart-pending-approval-run2.json`; owned
coordinator logs are under `target/m10-chaos/0d94672b37c3/`. The restart
workflow was `0486a17c-34aa-4d25-8f37-0bb43364f45f`, and its approval was
`60f3caf3-5d2c-4e05-985b-2673e74fd829`. The unique schema was dropped and both
spawned coordinator processes exited. The logs had no operator-token,
PostgreSQL-URL, or synthetic-marker pattern matches.

A preliminary attempt used the proposed `agentrix_test_m10_chaos` database,
which did not exist, and was recorded as `BLOCKED`; it created no schema and
launched no coordinator. A default-sandbox attempt to loopback was denied before
setup. The authorized retry used existing `agentrix_test_m10` with a unique
schema and passed. These setup blocks are not product failures or passes.

## Reproduction

```powershell
.venv\Scripts\python.exe scripts\run_m10_chaos.py `
  --database-url postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_m10 `
  --coordinator-binary C:\Users\Lenovo\Desktop\Agentrix\target\rc1-lowmem\debug\agentrix-coordinator.exe `
  --output target\m10-chaos\restart-pending-approval-run2.json
```

The runner accepts no command, port, or SQL from workflow/scenario input. It
allocates a loopback port, uses a UUID-derived schema, and bounds readiness,
HTTP, credential-setup, and process-stop waits. It never starts or stops
PostgreSQL or Redis. The output directory and raw report are ignored under
`target/` and should be retained with the local run evidence.

## Disposition

These three bounded process-level scenarios do not constitute the Campaign A
roll-up. They cannot establish every distributed-state invariant, provider
idempotency guarantee, or overall M10 completion. Results apply to the recorded
binary hash and local test environment only.
