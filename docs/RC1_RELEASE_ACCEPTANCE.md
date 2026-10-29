# RC1 release acceptance — 2026-10-28

All feasible local RC1 checks are complete. RC1 publication is on hold; no stable-v1
approval is granted. No hosted CI, commit, push, cloud deployment, paid model
call, or new runtime/model download was performed.

## Revision and evidence scope

HEAD `25d1b031e45238ebd5297d0273ac4ac907765809`, branch `main`, with preserved
uncommitted M9 and release-hardening work. Package version remains 0.1.0.
This report covers the working tree, not the committed snapshot alone.
Prior reports were audited as historical evidence; results below distinguish
fresh RC1 runs, deterministic contracts and blocked real generation.

The execution plan/checklist is under `tasks/rc1/`. Current blocker severity,
reachability, remediation, verification, residual risk and release impact are
recorded in [release gates](RELEASE_GATES.md).

## Security audit and concrete fixes

Fresh `uv audit --locked`: 100 resolved, 98 audited, zero known vulnerabilities.
The separately installed approved embedding runtime's 45 pinned dependencies
also passed a fresh audit; this is separate from the project lock.
Fresh full npm audit: zero vulnerabilities. Chroma remains removed from the
supported optional dependency profile; its compatibility class fails closed.
No vulnerability was suppressed.

RC1 fixed two coordinator browser-boundary gaps:

1. Supplied untrusted Host values were accepted despite loopback binding.
   The coordinator now rejects nonlocal/duplicate Host and remote absolute-URI
   authorities, userinfo and malformed ports before handlers.
2. Cross-site browsers could reach a body-free cancellation POST when the
   workflow UUID was known. Unsafe-method requests with opaque, duplicate or
   nonlocal Origin now fail before handlers. Missing Origin preserves trusted
   nonbrowser local clients; local HTTP(S) origins preserve the Vite proxy.

Five new regression tests were run red/green; invalid port parsing was also
corrected during testing. Live fixed-stack requests returned Host 400 and Origin
403, with the pending workflow/steps unchanged. Worker/operator authentication,
M7 policy, lease fencing, persisted receipts and effect semantics were not changed.
ADR-046 and [independent security review](RC1_SECURITY_REVIEW.md) describe the
boundary and residual local-process trust. Independent focused checks passed
168 Python tests and 11 frontend security tests. This is not a multi-tenant,
arbitrary-code sandbox, comprehensive secret detector or exactly-once guarantee.

## RSA disposition

[RSA evidence](RC1_RSA_DISPOSITION.md): refreshed RustSec database commit
`99670cfc0bc574433034b75876a4b791ccaa2efb`, 1,380 advisories, one finding:
`rsa 0.9.10`, RUSTSEC-2023-0071. RustSec lists no patched release. The optional
chain is SQLx → SQLx MySQL → RSA; default, all-Agentrix-feature and target-all
active trees exclude RSA/MySQL. Isolated lock regeneration retained optional
dependencies; no safe compatible removal or patch was found. No dependency
rewrite or cryptographic workaround was introduced.

The final post-fix default release Cargo JSON has 349 compiler-artifact events
and 200 distinct package IDs, excluding the affected `rsa` crate and SQLx MySQL.
It is recorded in `target/rc1-rsa/final-release-build-summary.json`:

| Optimized binary | Bytes | SHA-256 |
| --- | ---: | --- |
| coordinator | 12,204,544 | `7df6d861a5cbf8d8b0dfdea7e87b7e5db383707327a4b61ae052fc7f85b683b1` |
| worker | 7,017,984 | `529d42d257c6f6ccf75cc2da6e5825cfab20149b79d595081e3f02493e2faba0` |

Both have default features, not test-support fixtures. The lockfile audit remains red:
inactive build reachability is not an advisory fix or risk acceptance.

## RAG, generation and groundedness

[Groundedness acceptance](RC1_GROUNDEDNESS_ACCEPTANCE.md) provides the versioned
six-document/four-query synthetic dataset, labeled passages, reference answers,
contradictory evidence, distractors, citations and abstention cases. The harness
uses existing BGE embeddings, corpus/pgvector, Ollama generation and evaluation
contracts. No competing provider framework was added.

Two fresh real retrieval-only runs reused the approved local BGE cache and
pgvector: 11 documents, 12 chunks, 12 queries, k=3. The ten positively labeled
queries had recall/MRR/nDCG 1.000; across all twelve, precision was 0.306 and hit
rate/MRR 0.833. Mean retrieval latencies were 120.5 and 154.0 ms. Ordered rankings
and dataset/model hashes matched. Provenance, dimension
rejection and schema cleanup passed. Neighbors were returned for both
unanswerable queries; no abstention or generated-answer quality is claimed.

Real generation-groundedness is **blocked**: neither an installed generation
runtime nor a generation model was found. The owner explicitly chose to keep
generation pending after reviewing the bounded runtime/model download proposal;
no download or generation request was made. The new harness's real-PostgreSQL
contract tests use deterministic fake generator/embeddings and establish
transaction visibility, failure preservation and cleanup only. Their scores
are not real-model evidence. Citation checks are scoped reference-passage/fact
checks, unsupported-claim diagnostics are lexical, and optional judges are
fallible. A real repeated-trial generation result/variance remains unavailable.

Independent acceptance review identified and drove fixes for uncommitted index
setup, lost partial observations, mixed judge/generation timing and provenance
limitations. The final real-PostgreSQL contract regression passed, and the
independent re-review found no remaining mandatory harness finding. Later parent
review also replaced a resolvable current-vs-archived draft conflict with equally
dated, equally ranked conflicting feeds; the final integrated run includes that
dataset. None of these deterministic checks is a live-generation quality result.

## Licensing and installation

[Licensing/packaging audit](RC1_LICENSING_PACKAGING.md) verified unchanged root
Apache-2.0 text, matching package copies, SPDX metadata, wheel/sdist contents,
frontend notices and a Rust notice candidate containing 346 exact text files
for 196 active normal/build registry packages. Independent verification matched
all notice hashes. A notice inventory is not legal authorization to publish.

Fresh wheel/sdist builds and clean core/sdist/Bedrock-extra installs passed
offline from the existing uv cache; online installation initially failed DNS.
Dependency checks and installed CLI startup passed. Installed-wheel unsafe
refund deliberately failed its effect-bound assertion; its complete recording
strictly replayed 3/3 interactions with no recommits, and regression matched.
Other provider integrations remain optional and are covered by supported-profile
tests; no live provider call was made. Python 3.12.10 and Rust 1.99.0 were used.
Declared Rust 1.85 compatibility was not compiler-tested; active metadata contains
no declared minimum above 1.85, but 51 active registry packages omit that field.

## Real infrastructure, workflow, approval and browser

Owned RC1 containers: cached PostgreSQL 18.6/pgvector 0.8.7 and Redis 7,
fixed loopback ports 33559 and 33560, ownership run
`0970bbd51a2840c3be63169142464fdf`. Separate regression/RAG/M7 databases use
the disposable `agentrix_acceptance` role. No unrelated resources were changed.
Trust authentication is restricted to this disposable loopback acceptance
container; it is not a recommended production configuration.

[Full-stack report](RC1_FULLSTACK_ACCEPTANCE.md) records fresh fixed-binary
coordinator/Rust worker/Python worker/Studio/Vite startup at 8080/8765/5173.
Both workers were active. Authenticated M7 approval, completion, refresh,
reload/reauthentication and history passed in isolated Edge with the browser
sandbox option requested. Ten Studio views observed 58 successful API responses;
persisted graph/timeline/trace/steps/attempts and inspector evidence loaded.
The registered local support-policy simulation passed two assertions; notices
served HTTP 200. No page errors occurred. Empty Replay/Evaluations views are
page-state checks, not claims of replay execution or live-model evaluation.

The protected provider-effect restart cohort completed ten approved workflows:
eleven provider invocations, ten committed effects, zero duplicate commits,
one lost acknowledgment, one idempotent replay and four committed operations
recovered from persisted evidence. All starts had approval receipts; negative
pending/forged/rejected/expired cases made no additional provider calls.
All app/cohort processes were stopped and scoped log scans found no generated
credential/marker matches. A final repeat with the exact optimized default-feature
binaries also passed (`rc1-989e0b251624`, 14:16:02–14:16:41 UTC): both workers
active, M7 approval `fce97443-a5a8-43a7-a73f-bf9f479a5a2f`, eleven approval API
200 responses, ten Studio views/58 successful responses and two passing local
simulation assertions. This verifies release-binary startup/migrations and worker
compatibility, not only a test-support build. Raw evidence is under
`target/rc1-fullstack/rc1-989e0b251624/`. After final tests, the two ownership-verified
parent containers and their anonymous volumes were removed. The PostgreSQL
container had been renamed with the M4.6 acceptance prefix solely for its owned
restart test; its ownership label and fixed endpoint remained unchanged. Models,
environments, binaries, notices and redacted evidence under `target/` were retained.
No unrelated resource or Docker/WSL service was stopped or deleted.

## Final regression results

| Gate | Fresh RC1 status |
| --- | --- |
| Python supported profile | 1,045 passed, 2 dedicated-container cases skipped, 9 live-provider tests deselected; 275.97 s |
| Ruff / formatting / mypy | passed; 315 Python files formatted; 120 SDK source files and RC1 harness typed |
| Rust format / Clippy | passed on final hardened source, warnings denied |
| Rust workspace / explicit process tests | 228 passed, 16 normally ignored; all sixteen passed explicitly (12 worker/crash, 3 Redis security, 1 Redis lifecycle) |
| Optional OTLP current-source profile | rebuilt with coordinator test-support/otel and worker otel; combined-worker and exporter-failure isolation both passed, 81.38 s |
| Final release build / closure | passed, 3m53s; 200 package IDs, affected RSA/MySQL crates absent; optimized full-stack run passed |
| Frontend typecheck/lint/tests/build | passed; 248 tests / 30 files, 121.75 s; production build 7.46 s |
| Python/npm audits | clean as scoped above |
| Cargo audit | failed on one inactive RSA lockfile advisory |
| Clean installs / CLI / strict replay | passed; separate frontend offline clean install/build also passed with lifecycle scripts disabled and notice hashes matched |
| Real M7/browser/protected recovery | passed on fixed stable binaries |
| Real local semantic retrieval | passed; generation remains blocked |
| Hosted CI | explicitly excluded; no run launched or claimed |

The two Python skips were subsequently run with the same owned fixed-port
PostgreSQL container named for the M4.6 guard: both restart and trace-redaction
cases passed in 26.48 s. This does not alter the literal broad-run skip count.
Nine live-provider tests remain unexecuted because this initiative authorizes no
paid/cloud model calls. The first standalone Redis wrapper attempt failed three
cases at PostgreSQL pool connection setup; the identical cases passed against
the verified parent database, and a cached-build repeat of the original wrapper
then passed all four cases. Preserve all three logs; do not count the failed
attempt as passing or infer a proven root cause beyond its observed connection timeout.

The broad Python run initially used pre-existing optional OTLP binaries. To
close that source-version gap, current-source binaries were rebuilt and both
affected integration cases rerun successfully. Previous binaries were retained
under `target/rc1-otel-previous/`; final identities and build/test logs are in
`target/rc1-otel-binary-manifest.json` and `target/rc1-otel-*.log`.

Default and one-job debug-symbol Rust attempts were interrupted after linker
memory pressure stalled the host. The final full suite uses a separate target,
one build job and debug symbols disabled; test assertions and debug assertions
remain enabled. Interrupted runs are not counted as passes or test failures.
Sandbox cache/temp/Windows asyncio failures were resolved with workspace paths
and approved local execution; historical failures remain documented in the
workstream reports. No security restriction was bypassed.

The first integrated Python run was interrupted after infrastructure-dependent
failures. A first-failure diagnostic isolated coordinator PostgreSQL connection
failure. Inspection showed both owned containers had stopped cleanly during a
long continuation pause (exit 0, `OOMKilled=false`; PostgreSQL logged fast
shutdown at 09:42 UTC). The source of that stop was not attributed. After
label-verified restart, PostgreSQL and Redis connectivity were checked and the
whole profile rerun. No Docker/WSL-wide restart or unrelated resource change
was used. Logs retain the interrupted run and diagnostic failure.

The expanded Origin fragment test also failed once because `http::Uri` discards
fragments; an explicit rejection corrected the parser boundary. The subsequent
complete Rust workspace run passed all tests. No failing case was removed.

## Required owner decisions and remaining gates

1. Generation remains pending by explicit owner choice. Choose/install an approved local generation runtime and authorize its model
   download before any complete live groundedness run. Recheck available RAM
   and extraction disk requirements first; file size is not loaded RAM usage.
2. Confirm the authorized source copyright attribution/year and license intent,
   and the redistribution/license treatment of the synthetic evaluation datasets.
   No copyright identity or legal grant was invented.
3. Decide whether to bundle the BGE or generation model; include exact pinned
   model license/provenance if bundled. Review the Rust notice candidate and
   optional psycopg LGPL redistribution obligations for the intended package form.
4. Provide an authorized private vulnerability-reporting channel and approve
   artifact retention/privacy responsibilities. Local artifacts may contain
   sensitive inputs; field-name redaction is incomplete.
5. Resolve or explicitly disposition the inactive RSA full-lock audit gate under
   the project's release policy. This run does not silently accept that risk.

No v1.0 tag, version bump, publication or production-readiness claim was made.

## Reproduction

Use the exact scoped topology and commands in the linked reports. For this
machine's memory limit, complete Rust tests with:

```powershell
$env:CARGO_BUILD_JOBS='1'
$env:CARGO_TARGET_DIR=Join-Path (Get-Location) 'target/rc1-lowmem'
$env:CARGO_PROFILE_TEST_DEBUG='0'
$env:CARGO_PROFILE_DEV_DEBUG='0'
$env:CARGO_INCREMENTAL='0'
$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_acceptance@127.0.0.1:33559/agentrix_test_rc1'
cargo test --locked --workspace -- --test-threads=1
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
```

Build test-support coordinator and copy stable binaries before process/browser
tests; concurrent Windows builds must not replace executing binaries. Set
`AGENTRIX_DURABLE_TEST_DATABASE_URL`, explicit coordinator/worker binary paths,
`AGENTRIX_PGVECTOR_TEST_DSN` and `AGENTRIX_RC1_PGVECTOR_DSN` to disposable
databases for the supported Python profile. Then:

```powershell
uv run --locked pytest -q -rs
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
uv audit --locked
cargo audit
cd web
npm run typecheck
npm run lint
npm test -- --run --maxWorkers=1
npm run build
npm audit
```

## Recommendation

Retain this as the verified local RC1 engineering baseline, but **hold RC1/public
stable-v1 approval** while the full-lock advisory, real generation evidence and
owner legal/security decisions remain open. The technical corrections and
feasible checks are verified; the remaining model setup is an environmental/
authorization gate, and publication decisions belong to the authorized owner.
No missing live test is counted as passed. No version bump, tag or publication
was performed. The exact dirty-tree source manifest and evidence remain under
`target/rc1-final-source-manifest.json` and the linked workstream artifacts.

## Final evidence inventory

The nine deselected live-provider tests are listed in
`target/rc1-live-test-inventory.txt`; collection alone did not invoke providers.
The two dedicated-container skips were subsequently executed separately as
reported above. The final source manifest excludes private `.agentrix/` data,
credentials, ignored caches and build artifacts. Owned application services,
PostgreSQL/Redis containers and their anonymous volumes were removed after
verification; retained evidence and preexisting resources were preserved.
