# M10 Campaign A — security, correctness and chaos acceptance

Status: bounded local Campaign A verification completed with explicit gaps.
Release approval remains on hold; this is not exhaustive security certification.

## Architecture-specific threat model

| Boundary / assets | Intended authority | Attack / verification |
| --- | --- | --- |
| Browser → Vite proxy/coordinator/Studio | Loopback developer, Host/Origin guards; operator token for protected M7 operations | Cross-site requests, hostile authority/Origin, forged actors, malformed bodies, XSS and stale state |
| Worker → coordinator | Worker credential + registration generation + attempt/fencing context | Spoofed identity, old generation, duplicate/out-of-order submissions, expired leases |
| Coordinator → PostgreSQL | Authoritative transactional state, row locks and constraints | Cancellation/completion races, rollback, FK/unique checks, restart/reconnect |
| Redis → polling scheduler | Wake-up hint only, never execution authority | Forged hints, Redis outage/restart and polling fallback |
| Model/retrieval/tool text → managed execution | Content untrusted; installed handlers and immutable server policy control operations | Prompt/tool role spoofing, exfiltration instructions, malformed arguments, policy override attempts |
| Provider config → adapters/metadata | Credentials resolved locally at execution; never browser values | Synthetic-key capture/redaction, safe errors, no credential serialization |
| Artifact JSON → readers/replay/browser | Bounded schema/canonicalization; recordings unsigned and local-writer trusted | Corruption, duplicate keys, symlink/path traversal, excessive size, unavailable payloads |
| Replay → registered installed Python | Only managed boundaries are offline; arbitrary installed Python remains trusted | Explicit network denial around tests; zero managed live fallback; mismatch fails closed |

Privileged actions: policy-bearing creation, approval/rejection, credential provisioning/rotation, protected effect dispatch and reconciliation. Plain workflow creation/cancellation/read routes are intentionally available to trusted local processes; this is not multi-user tenancy. Missing browser Origin is compatible with CLI/SDK and is not authentication. A loopback attacker with arbitrary local code/file write is outside the browser isolation claim. Arbitrary installed Python tools are not sandboxed. No claim of universal prompt-injection prevention, cryptographic artifact integrity, or exactly-once external effects is made.

## Evidence organization

The pre-campaign dirty tree is retained in `target/m10-a/baseline-status.txt`.
Git revision and final source hashes will be captured after remediation. Per-domain
reports distinguish new checks from historical RC1 evidence. Runtime infrastructure
is uniquely labeled, loopback-only PostgreSQL/pgvector (33559) and Redis (33560),
with bounded container memory and isolated test databases/schemas. No external
penetration testing, provider invocation, model download, CI, commit or push.

Full scenario matrix, findings, reproductions, fresh regressions and cleanup are
filled after the corresponding actual runs; no pending scenario is counted PASS.

## Revision, scope and file ownership

HEAD `25d1b031e45238ebd5297d0273ac4ac907765809`, branch `main`; package 0.1.0.
The heavily dirty preexisting M9/RC1 work was preserved. This report applies to
that working tree plus Campaign A changes, not the committed snapshot alone.
Final source hashes/status are retained under `target/m10-a/`; private
`.agentrix/`, `.env` and AWS credentials are excluded from inventory/export.

Five Luna workstreams covered API, replay/artifacts, Studio, coordinator chaos,
and independent verification, followed by a separate final Luna review. Root
owned infrastructure, seeded DB tests, wire probes and integrated regression.
No M7 authorization, policy, lease, retry, receipt or durability semantics changed.

## Findings ranked by release impact

| Finding | Severity / status | Reproduction, root cause and correction |
| --- | --- | --- |
| `rsa 0.9.10`, RUSTSEC-2023-0071 | Existing advisory; release gate remains FAIL | Fresh Cargo audit still finds the optional SQLx/MySQL lockfile chain. Active default/test-support dependency trees exclude it; no patch/suppression was introduced. See RC1 RSA disposition. |
| Field-name redaction, unsigned artifacts, filesystem TOCTOU and trusted installed Python | Documented residual risks, not a newly reproduced boundary bypass | Free-text credentials are not comprehensively detected; local artifacts are not authenticated/confidential stores. A compromised local account or native plugin can exceed managed boundaries. |
| Automatic missing `/favicon.ico` | Low; FIXED | Repeated actual browser runs logged 404 despite all security checks passing. `web/index.html` now declares `rel="icon" href="data:,"`; the final browser regression asserts it and permits no 404 exception. No visual redesign. |
| Vacuous storage canary / ambiguous locator / expected-error accounting | Acceptance-harness defects; FIXED | Independent review found storage checked before secret delivery. Final harness requires delivered canaries first; uses exact Scenario label; separately counts only the deliberately injected 503. Earlier failed attempts remain retained. |

No new critical/high product vulnerability or M7 authorization bypass was
confirmed by the bounded campaign. This is an assessment result, not a proof
that no vulnerability exists. No production API/framework rewrite was needed.

## Authorization and HTTP boundary results

[API workstream](M10_API_SECURITY.md). Three new Rust API tests passed, and
were repeated in the full workspace. Malformed/invalid UTF-8 requests,
duplicate modeled JSON fields, oversized bodies, traversal-shaped URLs,
unexpected methods, missing operator auth, caller-supplied actor and duplicate
Authorization headers fail closed with bounded errors. Existing fresh tests
cover worker credentials, expired registrations, stale generations, rotated
operator tokens, payload-binding changes, rejected/expired approvals, competing
approve/reject and late decisions after cancellation. Real M7 API/browser
approval, rejection, idempotent decisions, refresh and reauthentication passed.

Six raw TCP probes against the actual listening coordinator returned:
conflicting Content-Length 400; invalid header control 400; duplicate Host 400;
remote absolute authority 400; hostile Origin on an unknown POST route 403;
valid liveness 200. Payloads/responses were bounded, with no attacker-value
reflection. These are request-smuggling indicators in a single Hyper listener,
not an exhaustive proxy/intermediary smuggling campaign.

Unauthenticated ordinary no-policy creation/cancellation/reads are intentional
local-process operations, NOT APPLICABLE as multi-user auth defects. Backend
M7 protection is tested independently of buttons. The single local operator
model does not support a second concurrently authorized tenant principal.

## Secrets, prompt/tool and artifact results

[Replay/artifact workstream](M10_REPLAY_SECURITY.md). Synthetic authorization
keys were absent from persisted recording payloads; redacted data becomes
unavailable for exact replay and fails closed. Malformed JSON, duplicate keys,
NaN, invalid UTF-8, bounded reads and unregistered tool/invalid argument cases
were directly tested. Prompt/role/exfiltration-like strings remain data; this
is not evidence that a real model resists prompt injection. Server policies,
not text or model refusal, remain authoritative.

Strict replay was exercised twice under explicit monkeypatched Python socket
`connect`/`connect_ex`, connection helper and standard HTTP denial hooks. A
sentinel address was denied before network access. During the two replays:
zero intercepted connection attempts and zero live registered-handler calls.
The denial is process-local Python API instrumentation, NOT an OS firewall;
trusted subprocess/native/unmanaged code is outside this guarantee. Existing
fresh replay tests also cover missing/extra/changed inputs, unavailable
recordings, cancellation, managed-model/retrieval captures and mismatch paths.
Durable M7 events are not an M2 managed recording format; approval replay is
NOT APPLICABLE as an M2 capability.

A mocked symlink guard preserves the target; a real Windows symlink creation
attempt is BLOCKED (`OSError`, WinError1314: required privilege not held), not passed. A fresh owned capability probe confirmed the exact error in `target/m10-a/symlink-capability.json`. Same-UUID atomic replacement by the
trusted writer is intentional. Filesystem race-free protection is unsupported.
No real `.env`, `.aws` or preexisting `.agentrix/` data was inspected/exported.
Full-stack scans of 20 owned logs found zero generated operator/worker
credential or synthetic-marker matches; chaos logs similarly had zero matches.
This scoped scan is not comprehensive secret detection.

## Distributed state, database and property checks

Three new DB tests passed: 32 reproducible seeds race competing workers,
completion, renewal and cancellation; forged fencing cannot commit; eight
subsequent operations per seed preserve the exact terminal record. Events stay
contiguous with one terminal workflow event and one completed attempt per
sequence. Database-clock expiration/reassignment rejects stale completion and
renewal; cancellation fences the new claim. These seeds choose among a small
fixed set of patterns, not broad model-based exploration.

Duplicate workflow IDs, FK violation and invalid-state CHECK failures preserve
state; explicit transaction rollback preserves the original name. Migration
apply/verify is idempotent on the migrated database. Fresh existing workspace
tests cover clean migrations, representative legacy-chain backfill, failed
completion-event rollback, graph partial-write rollback, remote duplicate
acknowledgment and historical attempts. Direct duplicate-attempt-ID SQL
insertion and all arbitrary illegal SQL transitions were NOT TESTED; application
invariants, not arbitrary administrator SQL, are the supported boundary.

## Crash and infrastructure chaos evidence

[New coordinator chaos](M10_CHAOS_ACCEPTANCE.md), run `0d94672b37c3`:

| Scenario | Initial / injected fault | Observed recovery and persisted evidence | Status |
| --- | --- | --- | --- |
| Pending approval restart | WAITING_APPROVAL, 0 attempts; terminate coordinator | Ready in 297ms; same 4 workflow/1 approval events, same pending binding, 0 attempts/external operations | PASS |
| Cancel after restart | Persisted pending approval | 172ms cancel/readback; CANCELLED workflow/step, SUPERSEDED approval; 6 contiguous workflow/2 approval events; 0 attempts/external operations | PASS |
| Concurrent approve/cancel | Second pending workflow | 766ms race; approve409/cancel200, terminal CANCELLED/SUPERSEDED, 0 attempts/external operations | PASS |
| Duplicate decision | Third pending workflow | Identical decision responses; one APPROVED audit event, one pure-handler attempt, COMPLETED, 0 external operations | PASS |
| Eight worker/transport process faults | Registration ack loss, claim loss, renewal interruption, result commit/ack loss, diagnostic loss, worker/coordinator termination, PG session termination | Eight explicit process tests passed; checks receipts, fences and persisted result/event counts | PASS |
| Four worker process scenarios | Independent workers, stale generation, approval restart, worker expiration/reconnect | Four explicit process tests passed | PASS |
| Redis forged/duplicate hints and unavailable Redis | Disposable wrapper-owned Redis and PG | Three explicit hint-security tests passed; hints cannot authorize a result or block DB claims | PASS |
| Redis stop/start plus coordinator/worker restart | Wrapper checks exact container name/run label before control | Lifecycle test passed; polling completes while Redis is unavailable; DB authoritative completion is unique | PASS |
| Real loopback provider faults | Local fake Ollama HTTP listener; no runtime/model installed | 429, malformed JSON, partial response, timeout and cancellation each classified correctly; one request each, max_retries=0, no fallback; owned tasks closed | PASS |

Process scenarios use pure/internal state except existing explicit receipt
contracts. Zero external-operation rows in the new chaos scenario does not
establish exactly-once external effects. No paid/provider/model call occurred.
Existing process evidence is retained in `target/m10-a/rust-process.log` and
`redis-acceptance.log`; the finite tests are not exhaustive instruction-level
kill coverage. Deterministic instrumentation replaces unsafe host-wide faults.

## Studio browser acceptance

[Studio workstream](M10_STUDIO_SECURITY.md). Final actual-stack run
`m10-be9f72e0ae8a` passed with PostgreSQL/Redis, coordinator, Rust/Python workers,
Studio API8765 and Vite5173 (coordinator8080). Both workers ACTIVE, ten console
routes and 58 successful API responses, persisted steps/attempts/trace inspector,
M7 authenticated approval and refresh, plus a registered support simulation with
two passing assertions. Empty Replay/Evaluations routes are page-state evidence,
not execution of replay or model evaluations.

The same browser ran synthetic XSS/stale response/error payloads through the
real React code via Playwright routing. Script did not execute; stale data did
not replace current selection; two error-canary responses were delivered before
visible-text/storage assertions. Page errors0, unexpected console errors0,
expected injected503 console errors1. A separate trace-viewer component test
checks malicious trace content and retry behavior. Direct Studio health headers,
no-CORS response and missing/hostile/combined-Origin mutation denial passed.
Credential/model registry in this scrubbed runtime has no live model configured;
the runtime live-test branch is NOT APPLICABLE, while synthetic API tests verify
the disabled server gate makes zero mock-provider calls.

## Explicit gaps and exclusions

| Scenario | Classification | Reason / practical limit |
| --- | --- | --- |
| Actual filesystem symlink target creation | BLOCKED | Windows `OSError`, WinError1314 (privilege not held), errno22; mocked guard is separate evidence |
| Native/subprocess OS-wide network denial | NOT TESTED | Managed replay and Python socket hooks tested; no OS sandbox claim |
| Safe isolated disk-full device/filesystem | NOT TESTED | No dedicated bounded filesystem provisioned; host disk deliberately not filled; existing write-failure tests exercise explicit persistence errors |
| Sustained CPU/RAM exhaustion or large-scale flood | NOT TESTED | Containers constrained to384/96MiB and requests bounded; no host-wide exhaustion |
| Exhaustive instruction-boundary worker kills, full randomized model checker | NOT TESTED | Named process fault boundaries and32 deterministic race seeds only |
| Browser stale cancellation double-click/oversized logs/all Markdown variants | NOT TESTED as a complete browser matrix | Server terminal/concurrent cancellation and React escaping tested separately; no claim every browser rendering/input form was fuzzed |
| Cross-workflow approval ID substitution by a second valid operator | NOT TESTED in a multi-principal deployment | Single persisted operator identity; binding/stale payload/unknown actor and protected start checks passed |
| Full proxy request-smuggling, CRLF redirect and browser preflight corpus | NOT TESTED | Six listener probes, bounded route contracts and no-CORS headers only |
| Live cloud provider/AWS/RAG generation security | NOT TESTED; excluded | No paid calls/downloads authorized; local fake provider and retrieval contracts only |
| Arbitrary installed Python file/network confinement, multi-user tenancy | NOT APPLICABLE | Explicitly outside local-first trust model |

Remaining scenarios are not silently converted into passes. Prior RC1 live
local semantic retrieval is historical context, not new Campaign A real-model
quality evidence. No universal prompt-injection prevention, production security,
cryptographic recording integrity, or exactly-once external-effect claim.

## Full regression and audits

| Check | Fresh result | Retained evidence |
| --- | --- | --- |
| Python supported installed profile, real PG/pgvector and owned restart cases | **1063 PASS, 1 BLOCKED/skip, 9 live deselected**, 295.84s | `target/m10-a/python-full-verified.log` |
| Ruff / format | PASS; 327 files formatted | `ruff-final.log`, `ruff-format-final.log` |
| SDK mypy / campaign CLI harness mypy | PASS; 120 SDK sources and 2 harness sources | `mypy.log`, `mypy-harness.log` |
| CLI help | PASS | `cli-help.log`; CLI execution/replay cases are also in full pytest |
| Rust workspace | **234 PASS, 16 normally ignored**, zero failures | `rust-workspace.log` |
| Explicit Rust crash/worker tests | **12 PASS**, 43.99s +33.16s | `rust-process.log` |
| Redis security/lifecycle | **4 PASS**, 21.67s +16.52s | `redis-acceptance.log` |
| Cargo fmt / Clippy all targets warnings denied | PASS, Clippy19.20s | `cargo-fmt.log`, `clippy.log` |
| Rust workspace test-support build | PASS, 41.37s; no native/production changes after build | `rust-build.log` |
| Frontend typecheck/lint | PASS | `frontend-typecheck.log`, `frontend-lint.log` |
| Frontend tests | **249 PASS /31 files**, 100.98s | `frontend-tests.log` |
| Frontend production build | PASS; repeated after HTML correction, 2.97s | `frontend-build-final.log` |
| Five real-socket fake-provider faults | **5 PASS**, 7.49s; also included in final full Python | `provider-chaos-repeat.log` |
| Locked Python advisory audit | PASS: 100 resolved /98 audited, zero known vulnerabilities | `python-audit.log` |
| Frontend npm audit | PASS: zero known vulnerabilities | `npm-audit.json` |
| Cargo audit | **FAIL: one existing RSA advisory**, no ignored IDs | `cargo-audit.json` |
| Hosted CI / paid cloud tests | NOT TESTED, explicitly excluded | No run initiated |

Cargo audit refreshed 1,381 advisories at RustSec commit
`40f5be6fb12ed93fc591bf4ab23b7d793b3f2239`. Fresh active normal/build trees for
both default workspace and coordinator test-support exclude RSA/SQLx MySQL.
This does not make the full-lock audit green; publication policy disposition
remains open. No vulnerable Chroma extra was silently activated.

Full-stack tested binaries (test-support coordinator, standard worker):

- coordinator SHA256 `8e53a40b707ede41efdaf968bee6228056196d68854069170ee154044e899528`;
- worker SHA256 `ab1a096464592595fdb76f62ce65c131a40f7b52cd24a61ed7d4109e0cb44aa4`.

The optional OTLP binary profile used by existing Python process tests was
built during RC1 with the same production Rust source; no production Rust
code changed in Campaign A. No new optimized release-binary build is claimed.

## Failed/setup attempts retained

The first full Python profile returned 1054 passed/1 failed/3 skipped/9
deselected (346.74s): the separate disposable RAG database lacked a visible
`vector` type when the RC1 contract test ran. Later integration tests provisioned
the extension; before final rerun the parent explicitly verified `vector0.8.7`
in `public`. The final whole suite passed, including that contract test and
the two formerly skipped owned PostgreSQL cases. This was an environment
prerequisite, not a production workaround. Original log: `python-full.log`.

The first API test omitted scheduler claim setup. Initial fake-provider tests
re-awaited already-failed tasks during cleanup and placed client initialization
inside a tiny timeout budget; corrected fixture ownership/initialization then
passed. No provider error handling was changed to satisfy those tests.
Initial browser harness attempts failed on ambiguous labels and unclassified
resource errors; the independent storage check correction is documented above.
Sandbox attempts could not create Windows asyncio loopback/temp resources;
approved host-local execution succeeded without disabling security restrictions
or changing event-loop policies in the final run. Earlier block/failed logs
remain evidence, not counted passes. A nonexistent proposed chaos database
was replaced with a unique schema in the existing disposable test database.

## Independent verification

[Independent verification](M10_INDEPENDENT_VERIFICATION.md) records a distinct
Luna review plus final Luna review. Independently executed replay module:
9 passed/1 Windows symlink skip; independently executed provider-chaos5/5 and
trace security1/1. Reviewers examined the final browser/chaos scripts and raw
reports, identified and corrected the vacuous canary assertion, and found no
remaining demonstrated product defect or weakened assertion in their focused
scope. They did not independently rerun the whole workspace or browser. Parent
results are clearly distinguished from reviewer-run results.

## Reproduction commands

Run from the repository root in an approved local Windows environment; the
restricted command sandbox cannot access Docker or initialize all event loops.
Use only newly created/labeled loopback test services. Parent setup used cached
`pgvector/pgvector:pg18-trixie` (PG18.6/vector0.8.7) and `redis:7-alpine`,
`--pull=never`, memory384m/96m, published only at127.0.0.1:33559/33560. Test role
`agentrix_acceptance`, databases `agentrix_test_m10`, `agentrix_test_m10_rag`,
`agentrix_test_m10_m7`. Disposable trust authentication is test-only, not a
recommended shared/production setup. Before tests:

```powershell
# Use your newly owned container, never a persistent/user database.
docker exec <owned-pg> createdb -U agentrix_acceptance agentrix_test_m10_rag
docker exec <owned-pg> psql -U agentrix_acceptance -d agentrix_test_m10_rag -c 'CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;'
$env:CARGO_BUILD_JOBS='1'
$env:CARGO_TARGET_DIR='target/rc1-lowmem'
$env:CARGO_PROFILE_TEST_DEBUG='0'
$env:CARGO_PROFILE_DEV_DEBUG='0'
$env:CARGO_INCREMENTAL='0'
$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_m10'
cargo test --locked --workspace -- --test-threads=1
cargo build --locked --workspace --features agentrix-coordinator/test-support
cargo test --locked -p agentrix-coordinator --test fault_injection_process --test worker_process_acceptance --features test-support -- --ignored --test-threads=1
./scripts/run_m62_acceptance.ps1 -Suite redis -Output target/m10-a/redis-wrapper.json
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
```

Keep process-test binaries stable while they are running. Use absolute copied
binary paths; the retained parent orchestration is `target/m10-a/run_fullstack.py`
(its exact source is hashed in the evidence manifest). It invokes the repository
M7 API/browser and Studio smoke scripts plus the new M10 scripts, provisions an
ephemeral operator token to memory, and always stops its own process trees.
For a fresh checkout, start the same topology using the existing M7/Studio
setup documentation and supply its environment to these checked-in harnesses:

```powershell
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL=$env:AGENTRIX_TEST_DATABASE_URL
$env:AGENTRIX_COORDINATOR_BINARY='<absolute stable test-support coordinator.exe>'
$env:AGENTRIX_WORKER_BINARY='<absolute stable worker.exe>'
$env:AGENTRIX_PGVECTOR_TEST_DSN='postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_m10_rag'
$env:AGENTRIX_RC1_PGVECTOR_DSN=$env:AGENTRIX_PGVECTOR_TEST_DSN
$env:AGENTRIX_M46_PG_CONTAINER='<exact newly owned agentrix-m46-* container>'
uv --cache-dir target/.uv-cache run --locked pytest -q -rs
uv --cache-dir target/.uv-cache run ruff check .
uv --cache-dir target/.uv-cache run ruff format --check .
uv --cache-dir target/.uv-cache run mypy packages/python-sdk/src
uv --cache-dir target/.uv-cache run mypy scripts/run_m10_http_boundary.py scripts/run_m10_chaos.py
uv --cache-dir target/.uv-cache run agentrix --help
.venv/Scripts/python.exe scripts/run_m10_chaos.py --database-url $env:AGENTRIX_TEST_DATABASE_URL --coordinator-binary $env:AGENTRIX_COORDINATOR_BINARY --output target/m10-chaos/restart-pending-approval.json
# Already running local stack; no provider calls:
.venv/Scripts/python.exe scripts/run_m10_http_boundary.py --url http://127.0.0.1:8080
# Set the four local browser variables as documented in M10_STUDIO_SECURITY.md:
node scripts/run_m10_studio_security.cjs
uv --cache-dir target/.uv-cache audit --locked
cargo audit
cd web
npm run typecheck
npm run lint
npm test -- --run --maxWorkers=1
npm run build
npm audit
```

No test accepts shell/Python commands from scenario content. No global pruning,
Docker/WSL restart or unrelated process termination was used. The known older
unrelated CLI test processes were left untouched; only exact captured M10 probe
PIDs/command ownership were used to clean interrupted sandbox probe children.

## Final recommendation

Accept the **bounded local Campaign A evidence** for the tested working tree,
with the explicit BLOCKED/NOT TESTED/NOT APPLICABLE matrix above. Do not infer
full adversarial coverage, stable-v1 release approval or production certification.
Full supported local regression is green; remaining RSA policy, legal/privacy
release decisions and previously pending real generation are not resolved by
this campaign. No critical/high newly confirmed vulnerability remains open;
the known lockfile advisory continues to block the release gate. No commit,
push, hosted CI, paid API call, cloud deployment or model download was made.

## Campaign changes and cleanup

Campaign-owned files (all other dirty source is preexisting):

- `crates/agentrix-coordinator/tests/m10_api_security.rs`
- `crates/agentrix-coordinator/tests/m10_state_machine.rs`
- `tests/test_m10_replay_security.py`
- `tests/test_m10_provider_chaos.py`
- `tests/test_studio_api.py` (two direct action-gate regressions)
- `web/src/features/traces/trace-viewer.security.test.tsx`
- `web/index.html` (one explicit icon declaration)
- `scripts/run_m10_chaos.py`
- `scripts/run_m10_http_boundary.py`
- `scripts/run_m10_studio_security.cjs`
- six `docs/M10_*` reports, `tasks/m10-a/plan.md`, `tasks/m10-a/todo.md`, and the scoped roadmap entry.

Comparison with the prior65-file RC1 manifest confirmed only `ROADMAP.md`
changed among its inventoried files, by the Campaign A append. Baseline private
and ignored data was excluded from hashing. The new 68-line Studio test addition
and single HTML line did not overwrite existing source changes.

All owned app processes stopped; interrupted M10 sandbox probes were cleaned
by exact verified process-command/PID trees. Only the two exact labeled M10
containers and their inspected anonymous volumes were removed. Wrapper-owned
Redis/Postgres resources cleaned through the repository's ownership checks.
Ports8080/8765/5173/33559/33560 were all closed afterward. Raw ownership/cleanup
evidence: `target/m10-a/infrastructure.json`, cleanup PASS at2026-10-28
15:12:46UTC. Existing unrelated processes, cached images/models, source,
artifacts and local environments were retained.

Final SHA256 source manifest: `target/m10-a/final-source-manifest.json`.
It includes the working-tree changes and hashes the retained orchestration
source separately, plus revision, branch and exclusions. Final status is
`target/m10-a/final-git-status.txt`; no staged changes/commit/push were created.
The live-test inventory is `target/m10-a/live-test-inventory.txt`: nine tests
collected only, none invoked. Evidence under ignored `target/` is local and
must be preserved separately for review; it is not automatically distributed
with a future source archive.
