# Agentrix M11.1 — Final Security & Runtime Acceptance

**Verdict: PARTIAL PASS.** A saved encrypted credential completed a real four-node Studio workflow through the Rust coordinator and Python worker, with an authenticated local provider request and durable PostgreSQL output. M11.1 is not fully accepted because ambiguous-dispatch fault recovery and coordinator strict replay were not demonstrated; Redis and pgvector are unavailable, and performance benchmarks were not run.

## Scope and preservation

- Repository: `C:\Users\Lenovo\Desktop\Agentrix`; branch `main`.
- Tested source revision: `df49b0c615df10cb2d74430a37b3e46eb5876b46`; this matched the local `origin/main` ref. No live remote fetch was performed.
- The working tree already contained M11.1 changes and remains uncommitted. No reset, commit, push, or cleanup was performed.
- Acceptance ran against a dedicated schema, `m11_final_acceptance_20261031_2202`, inside `agentrix_test_m11`. It did not target `agentrix_test_app`; no application database or Docker volume was reset or deleted.
- The isolated schema now contains synthetic test credentials and four browser-created attempts/runs (three completed and one failed exploratory run). This test evidence was left intact.
- No paid provider or AWS inference calls were made. The provider requests below went only to the loopback fixture.

## Service and environment status

| Component | Address / version | Result |
|---|---|---|
| PostgreSQL | `127.0.0.1:55432`, PostgreSQL 18.6 | Ready; connected to `agentrix_test_m11` for acceptance |
| Rust coordinator | `http://127.0.0.1:8080`, `target/debug/agentrix-coordinator.exe`, v0.1.0 | `/health/ready` returned HTTP 200; current debug binary handled the tested run |
| Python worker | Worker `13720560-4485-4ed7-a96d-f8f87b134c19` | Coordinator reported 1 healthy of 1 registered; dedicated worker token configured |
| Studio API | `http://127.0.0.1:8765` | `/api/v1/health` returned HTTP 200 / ready |
| Studio | `http://127.0.0.1:5173` | Root returned HTTP 200; browser workflow passed |
| Loopback OpenAI-compatible provider | `http://127.0.0.1:18765/v1` | Authenticated synthetic-key requests were counted independently by the fixture |
| Rust workers | Coordinator registry | No Rust worker registration was present |
| Redis | Not configured | Coordinator reports `not_configured`; PostgreSQL polling fallback is active |
| pgvector | PostgreSQL test database | Not installed or available; vector/RAG acceptance could not run |
| Docker | Local engine | Unavailable; no container or volume changes made |

Coordinator console health was **degraded**, not fully healthy: PostgreSQL and the Python worker were healthy, while pgvector was unavailable and Redis was not configured. Redis wakeup/reconnect behavior was not exercised; only the health response confirmed that polling fallback was active.

## Gate results

| Gate | Result | Evidence |
|---|---|---|
| Baseline and owner isolation | **VERIFIED LOCAL INTEGRATION** | PostgreSQL owner/legacy-run tests passed. Run ownership is immutable and derived from authenticated server context. |
| Lease-bound credential resolution | **VERIFIED LOCAL INTEGRATION** | The browser-created run resolved its saved credential for the current worker attempt. Wrong owner, credential, provider, lease, fencing token, revocation and tampering checks are covered by PostgreSQL tests. Dedicated worker identities are enforced at credential and inference routes; shared group tokens are rejected for secret resolution. |
| Encrypted BYOK execution | **VERIFIED LIVE — LOCAL PROVIDER ONLY** | Browser → coordinator → PostgreSQL credential vault → current leased Python worker → existing managed Groq adapter → loopback HTTP provider → persisted result. No direct worker key injection was used. |
| Durable dispatch | **PARTIAL** | The successful attempt persisted `prepared → dispatch_reserved → dispatched → succeeded`, with request ID, usage, latency and finish reason. Ambiguous transitions exist in repository code, but the required crash/timeout fault-injection matrix and independent no-redispatch proof were not run. No explicit operator recovery endpoint was found. |
| Four-node handler execution | **VERIFIED LOCAL INTEGRATION** | The actual registered Input, Prompt Template, LLM Model Call and Output handlers completed through the coordinator, Python worker and PostgreSQL. |
| Browser execution and persistence | **VERIFIED LIVE — LOCAL STACK** | Playwright built and submitted the graph in Studio, observed the completed result, refreshed the execution page, and rechecked the persisted output. |
| Coordinator strict replay | **BLOCKED / NOT IMPLEMENTED** | No replay route or coordinator replay implementation was found under `crates/agentrix-coordinator/src`. SDK strict replay exists separately and does not replay this durable coordinator run. |
| Redis and pgvector | **BLOCKED** | Redis is absent/unconfigured. PostgreSQL 18.6 reports no available or installed `vector` extension. No RAG claim is made. |
| Performance benchmarks | **NOT TESTED** | The requested 30-run benchmark was not run because recovery and strict replay gates remain unverified. No benchmark numbers are claimed. |

## Real four-node browser workflow

The acceptance journey used the Studio UI at `http://127.0.0.1:5173/providers` to unlock provider management and save a synthetic credential, then opened `/workflows/new`, created the four nodes from the coordinator handler registry, configured mappings, validated, and submitted the workflow. The final test also checked provider-credential/session response bodies and all browser local/session storage for the synthetic key.

- **Final execution ID:** `ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b`
- **Inference attempt ID:** `96e708b9-8bb7-43ef-a66e-dc1b7511ea64`
- **Credential ID:** `a3061cde-0b90-445e-b2be-6fc0bb165d27` (metadata identifier only)
- **Final provider request ID:** `local-provider-request-3`
- **Provider URL:** loopback fixture, `POST /v1/chat/completions`; model `agentrix-local-openai-v1`
- **Provider HTTP result:** the local fixture accepted the bearer credential and returned a valid completion. Its independent counter recorded **3 authenticated requests across successful test runs**; the final run used request ID `local-provider-request-3`.
- **Usage:** 13 input tokens, 10 output tokens, 23 total; reasoning-token usage was absent; latency 78 ms; finish reason `stop`.
- **Persisted run:** owner-bound, status `COMPLETED`, 4/4 steps completed. The output row contains `Agentrix coordinates and observes AI workflow execution.`
- **Credential persistence:** provider `groq`, model `agentrix-local-openai-v1`, key version 1, ciphertext 89 bytes, nonce 12 bytes. The run owner, credential owner, provider, credential reference and worker matched; one credential-access audit event was persisted.
- **Secret checks:** the synthetic key was absent from scanned execution/trace/event database artifacts and six acceptance log files. Playwright verified it was absent from provider-credential/session response bodies and browser storage. No key value was printed.
- The isolated test schema also contains one failed exploratory workflow caused by an incorrect test mapping path (the test mapped a string where the prompt node expected an object). The test mapping was corrected; the final browser run passed. No application data was deleted to remove the exploratory evidence.

Screenshots from the final successful browser run:

- `target/m11-final-acceptance-private/evidence/m11-byok-validated.png`
- `target/m11-final-acceptance-private/evidence/m11-byok-completed.png`

The completed screenshot shows the coordinator execution record with four actual persisted step outputs and the final response. The trace panel reports diagnostic capture unavailable for this run; this was not represented as a complete distributed trace.

## Worker identity and security findings

The worker envelope key is derived from the authenticated worker's bearer token. A shared worker-group token would let a worker impersonate another worker identity, so the coordinator now supports dedicated worker ID → token configuration and refuses credential/inference endpoints when the request uses a shared group identity. Registration binds the worker ID to that dedicated authentication fingerprint; changing identity on re-registration is rejected. Route tests cover cross-worker token use and shared-token rejection.

The coordinator remains loopback-bound by default (`127.0.0.1:8080`). The local provider fixture also binds only to loopback and validates the synthetic `Authorization: Bearer` value before counting a request. The provider API key was never written to workflow input/output or returned in credential metadata. This proves local encrypted BYOK delivery through the worker path; it does not certify remote production transport or multi-tenant deployment security.

Ambiguous attempts are represented in PostgreSQL with `OUTCOME_UNKNOWN` and the workflow/step moves to `NEEDS_ATTENTION` in the failure and lease-expiry paths. However, this campaign did not kill a worker during a dispatched call and observe the independent counter across recovery, nor did it verify an audited manual recovery decision. The no-automatic-redispatch guarantee is therefore **not accepted based on code inspection alone**.

## Test commands and results

All results below were run during this acceptance campaign unless marked as baseline-only.

```powershell
cargo fmt --all -- --check
# PASS

$env:CARGO_INCREMENTAL='0'
$env:CARGO_BUILD_JOBS='1'
$env:AWS_LC_SYS_NO_ASM='1'
& scripts\cargo_acceptance.ps1 -Operation test -CargoArguments @('-p','agentrix-coordinator','--lib')
# 58 passed

$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_test_admin@127.0.0.1:55432/agentrix_test_m11'
& scripts\cargo_acceptance.ps1 -Operation test -CargoArguments @('-p','agentrix-coordinator','--test','postgres_integration','--','--test-threads=1')
# 33 passed against isolated agentrix_test_m11

& scripts\cargo_acceptance.ps1 -Operation clippy -CargoArguments @('-p','agentrix-coordinator','--all-targets','--','-D','warnings')
# PASS

.\.venv\Scripts\python.exe -m pytest -q
# 1252 passed, 16 skipped, 9 deselected

.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe packages\python-sdk\src
# PASS; 410 Python files formatted, mypy checked 130 source files

cd web
npm run typecheck
npm run lint
npm test -- --run
npm run build
# TypeScript PASS; ESLint PASS; 278 tests across 34 files; production build PASS

$env:AGENTRIX_TEST_OPERATOR_CREDENTIAL='<read from private local acceptance file>'
$env:AGENTRIX_TEST_PROVIDER_KEY='<read from private local acceptance file>'
npm run test:e2e -- --project=local-stack --grep "M11 final encrypted BYOK workflow"
# 1 passed; execution ID printed above; no provider secret printed
```

The Python worker/provider/credential-focused subset was also run separately: **26 passed**. A restricted sandbox invocation of `uv` could not persist its interpreter-cache file; direct repository `.venv` executables were used successfully instead. No test was disabled to hide that environment issue.

## Remaining blockers and next actions

1. Add and fault-test the coordinator's operator-authorized inference recovery contract. At minimum, kill/restart the worker after the local provider counter increments; prove the attempt becomes `OUTCOME_UNKNOWN`/`NEEDS_ATTENTION`, the counter does not increment again, and any explicit retry decision is durable and audited.
2. Implement or formally scope coordinator strict replay for recorded LLM responses. Replay must use stored responses, fail closed on missing/mismatched evidence, and demonstrate zero provider calls and no credential resolution.
3. Configure a local Redis instance and verify wakeup, polling fallback, disconnect/reconnect, and coordinator restart behavior. Current status only proves polling fallback.
4. Provide pgvector in an isolated compatible PostgreSQL environment, preserving current clusters/volumes, then run the RAG acceptance.
5. After gates 1–4 above pass, run the bounded 30-execution local-provider benchmark and report measured percentiles/throughput.
6. Run additional crash-boundary, cancellation, provider 429/500, and coordinator-restart fault tests. They were not run in this campaign.

## Final verdict

**PARTIAL PASS.** The most important offline BYOK path now works end-to-end: an authenticated owner saved an encrypted credential; the currently leased, dedicated Python worker resolved it; the managed adapter made an authenticated loopback HTTP request; the coordinator durably stored the result; and Studio displayed the persisted response after refresh. Ownership, provider, worker identity, fencing and secret-redaction checks have integration/unit evidence. M11.1 remains unaccepted until ambiguous recovery is fault-proven and audited, coordinator strict replay is verified, and the unavailable Redis/pgvector requirements are resolved or explicitly excluded from the milestone.
