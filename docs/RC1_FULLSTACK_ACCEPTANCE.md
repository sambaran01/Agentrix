# RC1 full-stack and browser acceptance

## Final parent verification repeats

After adding explicit malformed-Origin fragment rejection, the parent reran the
same API/browser scripts on the updated stable binary (`rc1-f9fcfb875e1f`). It
then reran the entire stack with the exact optimized default-feature binaries
(`rc1-989e0b251624`, 14:16:02–14:16:41 UTC). Both passed. The latter coordinator
SHA-256 is `7df6d861a5cbf8d8b0dfdea7e87b7e5db383707327a4b61ae052fc7f85b683b1`;
worker SHA-256 is `529d42d257c6f6ccf75cc2da6e5825cfab20149b79d595081e3f02493e2faba0`.
The optimized run again observed both worker runtimes active, eleven approval
API 200 responses, refresh/reload recovery, ten views/58 successful API responses,
zero page errors and a local simulation passing two assertions. The permission
checks still returned Host 400 and Origin 403 without mutation. No live model
action ran. All app roots were stopped; sixteen log files had no generated
credential/marker matches. Detailed initial workstream evidence follows.

Date: 2026-10-28. Baseline HEAD: `25d1b031e45238ebd5297d0273ac4ac907765809`, with the existing dirty worktree preserved. This workstream changed this report and ignored evidence under `target/rc1-fullstack/`; the existing API and browser runners were executed unchanged.

The fresh full-stack run **passed** against the coordinator containing the RC1 Host and mutation-Origin guards. It verifies the supported local single-operator path; it does not grant stable-v1 release approval.

## Stack, ownership, and executable identity

The stack ran from 08:03:03 to 08:03:36 UTC as `rc1-32797fa47efb`. PostgreSQL and Redis were the parent-owned disposable loopback instances identified by `target/rc1-infrastructure.json`, run `0970bbd51a2840c3be63169142464fdf`, ports 33559 and 33560. The full stack used database `agentrix_test_rc1_m7`, user `agentrix_acceptance`; it did not touch the root regression database or RAG database.

The coordinator ran at `127.0.0.1:8080`, an independent Rust worker and independent Python worker both registered `ACTIVE`, Studio API ran at `127.0.0.1:8765`, and Vite ran at `127.0.0.1:5173`. Studio's working directory was the owned run directory, so its `.agentrix` simulation artifacts remain under ignored evidence. No `.env`, `.aws`, cloud credential files, live provider actions, or model downloads were used.

| Executable | SHA-256 |
| --- | --- |
| `target/rc1-stable/agentrix-coordinator.exe` | `5aebc5cfa229da4430f72df83eba7ec0cf91159ddcf6c2e72efea5d0a7537a15` |
| `target/rc1-stable/agentrix-worker.exe` | `1313f6eb0d005e4c8be91e819ddaabe51bfb68c1be883b69c7138b4d2b7ab9d6` |

The parent built and copied these stable binaries before this run; the acceptance launcher did not run Cargo. The operator authority was provisioned with the copied coordinator's `operator-credential setup` command. Its plaintext stdout was captured only in memory, parsed without printing it, and supplied only to the acceptance subprocesses. The worker credential was generated in memory. Neither credential was written to evidence files.

## Fresh results

| Check | Result and exact evidence |
| --- | --- |
| Existing M7 live API runner | `scripts/run_m7_release_acceptance.py --coordinator-url http://127.0.0.1:8080` exited 0; run tag `cbecd1d8f5d4`. The runner required both worker runtimes active, observed `WAITING_APPROVAL` with zero attempts, rejected absent/invalid credentials with 401 and forged actor input with 400, replayed the identical decision safely, and rejected a conflicting decision with 409. |
| Approved Rust durable workflow | Workflow `6e543094-8281-40e5-9e32-8f7eb7e7cb57`, approval `035066a7-e0bc-4d73-9444-93948f02a82a`, completed through the independent Rust worker. Persisted approval detail and audit transitions were checked. |
| Rejected Python workflow | Workflow `7af4128c-6822-4a99-a8fd-261ffb8e76ea`, approval `09030458-cb69-44b6-8edd-d70ef02ae940`, persisted `REJECTED`, failed its workflow/step, and allocated zero attempts. |
| Live Host negative check | `GET /version` with `Host: rebind.invalid` returned 400. |
| Live cross-site mutation negative check | `POST /v1/workflows/8f112e05-c4ad-4ab3-9621-ca81e3706439/cancel` with `Origin: https://attacker.invalid` returned 403. The parsed workflow and step responses were identical before/after; the protected step remained `WAITING_APPROVAL`. The API harness's Origin-free CLI mutations still passed. |
| Existing M7 browser runner | `node scripts/run_m7_browser_acceptance.cjs` exited 0 for Python workflow `8f112e05-c4ad-4ab3-9621-ca81e3706439`, step `53031173-90d7-4a9a-98bb-38140c76382e`, approval `ce86fb7e-3c42-4581-923b-e0427af933ed`. It approved in the UI, observed persisted handler start/completion, refreshed, fully reloaded, reauthenticated, and recovered the decision and request history. All 11 observed approval API responses were HTTP 200. |
| Browser credential checks | After use, the credential was absent from rendered body and URL, local/session storage were empty, and a full reload cleared the credential field and required reauthentication. No page errors were observed. |
| Existing ten-view Studio smoke | `node scripts/run_m7_studio_smoke.cjs` exited 0. Overview, Workflows, workflow detail, distributed trace, Workers, Simulation Lab, Replay, Evaluations, Models & Providers, and System loaded. It observed 58 successful API responses, persisted graph/timeline/trace/steps/attempts evidence, active workers, and live/ready System state, with zero page errors and zero error-state panels. |
| Real local simulation from Studio | `support-policy-grounded-001` create request returned HTTP 201. Persisted run `28018929-3b24-4d6c-8642-b3fc0238da9d` was `PASSED`, with two assertion results. This is the deterministic local fixture, not model-generated groundedness evidence. |
| Bundled notices served | `/THIRD_PARTY_NOTICES.txt` returned HTTP 200 and included React inventory and license permission text. |
| Owned log secret scan | All 16 owned app/runner stdout/stderr files were scanned for the actual generated credentials, the versioned operator credential shape, and the `m7_secret_` marker prefix. No files matched. |
| App cleanup | All five owned root process trees were stopped successfully. A subsequent host query at 08:09:36 UTC found zero listeners on 8080/8765/5173 and no owned root PIDs. Parent-owned database/Redis containers remained running. |

The browser runs used installed Playwright Core 1.64.1 at `C:/Users/Lenovo/Desktop/Glassbox/frontend/node_modules/playwright-core` and installed Edge at `C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe`. Each runner created a fresh context with no stored cookies/origins and explicitly launched with `chromiumSandbox: true`. No personal browser profile, security-disabling launch flag, token-bearing trace, or screenshot was used. The launch option is verified; this is not an independent attestation of Windows browser kernel sandbox internals.

## Protected effect recovery cohort

The existing `benchmarks/distributed/run_effect_cohort.py` passed with `--m7-protected --workflows 10 --warmups 1 --concurrency 2 --delay-after-commit-ms 5000 --restart-after-commits 1`. It used the same fixed coordinator hash above through the explicit `--coordinator-binary` argument. This runner uses the coordinator's in-process Rust test-support handler and an audited separate loopback provider; it does not start a remote Rust/Python worker or prove remote effectful Python execution.

The run was 08:10:47–08:12:10 UTC, identifier `3aec22bae0cb`, in unique schema `agentrix_m6_effects_3aec22bae0cb` of the disposable M7 database. The runner created and dropped only that schema. The measured execution lasted 72.742 seconds; the one warmup and the explicit unsafe-provider probe were excluded from measured cohort counts.

| Measured evidence | Result |
| --- | --- |
| Persisted requests / approved decisions / completed workflows | 10 / 10 / 10 |
| Failed or unresolved workflows | 0 |
| Provider invocations / committed effects / duplicate committed effects | 11 / 10 / 0 |
| Lost acknowledgments / provider idempotent replays | 1 / 1 |
| Committed operations recovered from persisted evidence after crash | 4 |
| Provider operation identities matched persisted ledger | True |
| All handler starts had approved request/policy receipts and followed approval events | True |
| Pending, forged-decision, rejected, and expired approval cases | No provider calls or handler attempts; negative scenarios passed |
| Duplicate identical decision / conflicting decision | Safely replayed / rejected |

Lost-ack workflow `c74bbe88-c22d-4119-919e-30aa91385fc6` used stable operation identity `7cb50316-9eb3-4491-8094-a3c937aa50bd`. Before restart its first attempt was `AMBIGUOUS`, external operation `UNKNOWN`, and retry `SCHEDULED`; after restart its second attempt succeeded with `CONFIRMED_APPLIED`. The provider audit contains one commit for that identity. This establishes the tested provider-idempotency/reconciliation contract, not universal exactly-once external effects. A separate intentionally unsafe direct-provider repeat produced two commits and one duplicate, proving why the provider idempotency contract matters; those probe counts are explicitly separate from the protected workflow counts.

The expiry negative case uses the existing acceptance fixture that sets an expiry due in PostgreSQL and restores its immutability trigger; it does not claim a natural long-duration expiry wait. The raw [cohort report](../target/rc1-fullstack/effect-cohort/report.json) includes all workflow/approval IDs, persisted attempt histories, request/decision transitions, and dispatch receipts. The [provider audit](../target/rc1-fullstack/effect-cohort/report.provider-audit.jsonl) and [execution evidence](../target/rc1-fullstack/effect-cohort/execution.json) are retained. A target-only wrapper redirected the runner's existing sanitized process logs into owned evidence and tracked PIDs/schema cleanup; it did not alter the cohort assertions. All three cohort processes stopped, the schema was dropped, and all three retained error-level process logs were empty and had no credential/marker scan matches.

Reproduction with the same local prerequisites:

```powershell
.venv\Scripts\python.exe benchmarks\distributed\run_effect_cohort.py `
  --database-url postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_rc1_m7 `
  --coordinator-binary C:\Users\Lenovo\Desktop\Agentrix\target\rc1-stable\agentrix-coordinator.exe `
  --m7-protected --workflows 10 --warmups 1 --concurrency 2 `
  --delay-after-commit-ms 5000 --restart-after-commits 1 `
  --output target/rc1-fullstack/effect-cohort/report.json
```

The executed log-preserving wrapper is `.venv\Scripts\python.exe target\rc1-fullstack\run_effect_cohort_owned.py`; its exact delegated runner arguments, coordinator hash, PIDs, return codes, and schema cleanup are in `execution.json` above.

## Strict replay is separate evidence

The browser's Replay view correctly showed its empty local artifact-selection state; the Evaluations empty state was also expected. Neither empty state counts as a strict replay or semantic-quality pass. Fresh installed-wheel recording/replay evidence is in [RC1 licensing and packaging](RC1_LICENSING_PACKAGING.md): source run `37f0e5a9-c79a-47d1-9b42-df3e0e21f251`, complete recording `b6f6d702-24e8-40bc-82df-147aed2d246e`, 3/3 replay interactions consumed, no effects recommitted, regression `MATCH` for managed interactions and agent output. Replay assertions/final-state comparison remain unavailable as documented. That independent packaging workstream executed the replay CLI; this browser workstream did not rerun it.

## Reproduction and artifacts

Run from the repository root with the prebuilt fixed binaries, installed supported Python extras, installed frontend dependencies, installed Edge/Playwright Core, and the disposable local infrastructure above:

```powershell
.venv\Scripts\python.exe target\rc1-fullstack\run_fullstack.py `
  --coordinator C:\Users\Lenovo\Desktop\Agentrix\target\rc1-stable\agentrix-coordinator.exe `
  --worker C:\Users\Lenovo\Desktop\Agentrix\target\rc1-stable\agentrix-worker.exe
```

The target-only launcher records exact child commands, exit codes, working directories, binary hashes, PIDs, and results in [report.json](../target/rc1-fullstack/rc1-32797fa47efb/report.json). It launches the Python worker with `agentrix worker start --app agentrix.examples.python_worker:build_registry`, Studio with `agentrix studio serve --scenarios-dir <repository>/scenarios`, and Vite with `node web/node_modules/vite/bin/vite.js --host 127.0.0.1 --port 5173 --strictPort` from `web/`. It calls the three existing acceptance runners in sequence, passing the generated authority only through subprocess environments. [Cleanup evidence](../target/rc1-fullstack/rc1-32797fa47efb/cleanup-verification.json), `pids.json`, and the sibling stdout/stderr logs remain in that directory.

The first run, `rc1-4c864f8b14bc`, exited 1 before any app launched because the default tool sandbox could not connect to the loopback Docker port. An approved host-level check found the listener and expected databases; the same finite run then passed with approved local execution access. This was an execution-environment permission boundary, not a suppressed product test. Its failed report remains under `target/rc1-fullstack/`.

This workstream did not run Cargo builds, Python/frontend unit suites, hosted CI, deployment/publication, live cloud/model calls, or arbitrary remote Python effects. It collected browser `pageerror` events and HTTP outcomes; it did not independently collect every console warning, measure performance, or perform an exhaustive accessibility audit. Full regression/security/licensing/groundedness gates are covered separately by the consolidated RC1 report.
