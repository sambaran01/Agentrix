# Release hardening acceptance — 2026-10-28

Status: feasible local release-hardening gates verified; external and release
blockers remain explicit below. This document is not a stable-v1 approval.
No hosted CI, cloud inference, AWS infrastructure, commit, or push was performed.

## Baseline and working tree

HEAD: `25d1b031e45238ebd5297d0273ac4ac907765809`, branch `main`.
The working tree was already dirty: M9 roadmap/Bedrock evidence, the retry
integration timing correction, Bedrock smoke proposal/script/test, and existing
`.agentrix/` data were preserved. Release work adds dependency remediation,
acceptance harnesses/dataset/reports, licensing metadata/text, and documentation.
This report describes the uncommitted working tree, not the HEAD snapshot alone.

## Security and compatibility

[Security evidence](RELEASE_SECURITY_FINDINGS.md) records refreshed audits.
Chroma had four distinct unpatched advisories. Its optional extra and dependency
were removed from supported profiles; its compatibility class fails closed
before importing or calling Chroma. Migrate collections to Qdrant or pgvector.
This explicit optional-integration compatibility break is recorded in ADR-045.
`uv audit --locked`: 100 resolved, 98 audited, no known vulnerabilities.
The separately installed approved semantic runtime was also audited using an
ignored PEP-723 script pinning its 45 exact installed dependency versions:
45 audited, zero known vulnerabilities. Full and production-only npm audits
both reported zero vulnerabilities.

Rust `rsa 0.9.10`, RUSTSEC-2023-0071, remains in the lock via optional SQLx MySQL.
`cargo tree --locked --workspace --all-targets -i rsa` has no active path.
Fresh `cargo audit` loaded 1,380 advisories and failed on this one vulnerability;
no patched compatible release or safe lock pruning was found. No suppression
was added. This is inactive in supported builds but unresolved in the full lock
audit; it is not a clean Rust security audit.

Credentials remain outside tracked artifacts. Local services use loopback and
disposable state. This does not provide multi-user isolation, comprehensive PII
redaction, signed artifacts, or a production security certification.

## Infrastructure and M7

Docker Engine 29.9.2, cached `pgvector/pgvector:pg18-trixie` and `redis:7-alpine`.
Owned run `eb1e9fd4b9404ff0a105c9e78ef697f6`:

| Service | Endpoint / isolation |
| --- | --- |
| PostgreSQL | `127.0.0.1:26610`; `agentrix_test_release`, `agentrix_test_m7_release`, `agentrix_test_rag_release` |
| pgvector | extension 0.8.7 in the isolated RAG database |
| Redis | `127.0.0.1:26611`; non-authoritative coordination |
| Coordinator | `127.0.0.1:8080`, real PostgreSQL persistence and registered workers |
| Studio | `127.0.0.1:8765`, live model calls disabled |
| Vite | `127.0.0.1:5173`, actual coordinator/Studio proxies |

Initial PostgreSQL readiness and Redis PONG succeeded. The temporary PostgreSQL
trust-auth configuration is restricted to the disposable loopback container;
it is not a production configuration. Existing native PostgreSQL and unrelated
resources were not modified. Process/container ownership and cleanup are tracked
in ignored `target/release-infrastructure.json` and `target/release-acceptance/`.
After acceptance, all owned application processes and the two label-verified
release containers were stopped/removed, including their verified anonymous
volumes. The approved model cache, isolated environments and evidence under
`target/` were retained. No unrelated service or volume was removed.

M7 API/browser/process evidence is consolidated in
[M7 release acceptance](RELEASE_M7_ACCEPTANCE.md). The authenticated browser
approved a real Python workflow; refresh showed completion and full page reload
cleared the in-memory credential, then credential re-entry recovered persisted
approval/audit history. Native CUA activation timed out; isolated real Edge
automation used approved local execution with a fresh isolated browser profile.
The nine PostgreSQL approval integration tests passed. Fresh restart/fencing/
effect-cohort evidence and the fourteen passing scenario dispositions are recorded
in that report; no M7 production semantics were changed by release hardening.

The protected cohort completed ten workflows with ten committed effects, eleven
provider invocations, zero duplicate commits, one lost acknowledgment and one
idempotent replay. This verifies the documented provider-idempotency contract,
not universal exactly-once effects. Four real worker-process tests passed.

Supplementary real Edge acceptance covered ten Studio views: Overview, Workflows,
workflow detail, distributed trace, Workers, Simulation Lab, Replay, Evaluations,
Models & Providers and System. It observed 58 successful API responses, including
graph/timeline/trace/step/attempt endpoints; selected-step persisted evidence was
visible. A registered local support-policy simulation returned HTTP 201 and
`PASSED` with two assertions. Replay/Evaluations empty states were expected;
these page visits do not claim new live-model evaluation or artifact comparison.
No page errors occurred and both workers were active. Notices were served with
HTTP 200. A fresh approval/reload/reauthentication run also passed with 13 approval
API responses returning 200. Both final browser runs explicitly requested
`chromiumSandbox: true`; no independent Windows kernel sandbox attestation is
claimed. All owned app processes were stopped and their ports released.

## Real semantic RAG and groundedness

[Semantic acceptance](RELEASE_SEMANTIC_RAG.md) contains the model/dataset hashes,
commands, group denominators, and measured latencies. The user approved the local
FastEmbed/ONNX runtime and 67.4 MB BGE model; it was installed only under ignored
`target/`. There were no cloud model calls.

Two actual 384-dimensional ONNX/pgvector runs used 11 documents, 12 chunks,
12 queries (9 answerable, 1 ambiguous, 2 unanswerable), existing chunking and
embedding contracts, and isolated schemas. Ordered rankings matched across runs.
Dimension/profile rejection, provenance and schema cleanup passed; independent
inspection checked all 72 returned source versions against the dataset.

At k=3, the ten queries with positive labels had recall/MRR/nDCG 1.000.
Across all twelve queries, precision was 0.306, hit rate/MRR 0.833; recall/nDCG
exclude the two all-negative queries. Second-run mean retrieval latency was
160.2 ms, query embedding 32.0 ms, document-batch embedding 1,867 ms, insertion
31.5 ms. These are small-corpus local observations, not general quality or
performance guarantees. Nearest-neighbor retrieval does not abstain on the two
unanswerable queries. No local generation model exists: answer generation,
generated citations/abstention and model-judged groundedness remain pending.

## Packaging, licensing, and documentation

[Packaging evidence](RELEASE_PACKAGING_ACCEPTANCE.md) records clean wheel/sdist,
core, all-supported-extras, and Bedrock-extra installs, `uv pip check`, CLI
startup, installed simulation, recording, strict offline replay and regression.
Version is 0.1.0; Python 3.12.10 was tested. Other supported Python versions were
not tested. Core imports do not require frameworks, infrastructure or cloud keys.

Existing Apache-2.0 text was preserved and copied byte-for-byte into Python and
Rust distributions; SPDX metadata was aligned. No copyright owner or license
change was invented. Third-party inventory covers 88 Python distributions,
51 npm production packages and 200 active Rust dependencies. Frontend notices
include exact dependency license texts, with matching source/dist hashes.
Optional psycopg distributions declare LGPL-3.0-only; files are present but a
combined redistribution requires review. Compiled Rust dependency notices have
not been assembled into a release bundle; include/review them before binary
distribution. Registry publication was not attempted.

README, technology stack, security guidance and ADR-045 now explain the removed
Chroma extra. Historical reports retain their original evidence with dated
current-status notes. Quickstart evidence includes installed safe/unsafe
simulation, recording/replay/regression, durable workers and the local semantic
benchmark. Owner-provided private security contact and retention/privacy policy
remain public-release decisions.

## Automated checks

| Check | Current evidence |
| --- | --- |
| Python supported-extras suite | 1,018 passed, 14 skipped, 9 live tests deselected; final full run, 85.05 s |
| Review RAG harness tests | 6 passed, including source-version and error-redaction negatives |
| Real durable Python/Rust/PG/LangChain/LangGraph | 11 passed, 1 initially skipped; dedicated restart + trace-redaction run subsequently passed 2/2 |
| Vector contracts with live pgvector | 15 passed |
| Ruff / formatting | passed; 303 Python files formatted |
| mypy | 120 SDK source files passed |
| Rust format / Clippy | passed; filesystem hard-link fallback warnings, no code lint errors |
| Rust workspace tests | 223 passed, 16 ignored by default, zero failed; all sixteen subsequently passed explicitly (8 crash, 3 Redis security, 1 Redis lifecycle, 4 worker process) |
| Rust release build | passed |
| Rust debug build | passed after stopping the owned worker holding its executable; release coordinator readiness/version/migrations and missing-config smoke passed |
| Frontend install/typecheck/lint/tests/build | passed; npm ci installed 278 packages; 248 tests / 30 files, 159.38 s; production build 5.41 s |
| Frontend production dependency audit | zero vulnerabilities; bundled third-party notices hash-verified |
| Online Python audit | passed, 98 packages |
| Isolated embedding runtime audit | passed, 45 exact installed dependencies |
| Full npm dependency audit | zero vulnerabilities, including development tooling |
| Online Rust audit | failed, one inactive RSA lockfile advisory |
| Hosted CI | explicitly excluded; no run launched or claimed |

The Python default profile deselects nine explicitly live model tests. All
fourteen infrastructure-gated skips were subsequently exercised: eleven durable
cases, live pgvector, PostgreSQL restart and diagnostic redaction. Separate
results do not change the literal default-run skip count. Unexecuted live-provider
tests remain pending, never counted as passing.

Existing route splitting remains intact: main JS is 338.24 kB (104.13 kB gzip),
largest lazy Overview chunk 407.77 kB (118.16 kB gzip), with no large-chunk
warning. This initiative does not claim improvement over the preceding split build.

## Failed attempts and corrections

The first crash matrix omitted the repository-required `test-support` feature;
three cases failed before that run was stopped. The correct-profile rerun passed
all eight. A concurrent Windows debug build failed replacing an owned executing
worker; serialized shutdown/build passed. No production workaround was added.

The first dedicated PostgreSQL restart setup used an auto-assigned Docker host
port. Docker changed it on restart, and both tests failed against a stale DSN.
A reserved fixed loopback port, as used by the repository runner, passed both
tests in 24.23 s. Failure/corrected logs remain in `target/release-restart-*.log`.
Native CUA activation timed out; actual browser automation is identified above.

The disposable infrastructure wrappers previously removed containers without
their anonymous volumes. Their cleanup now uses `docker rm --force --volumes`
on the same owned container identifiers. Four leftover volumes from earlier
attempts were correlated to this run's containers using Docker mount/destroy
events, checked for no remaining references, and removed. No global prune or
unrelated volume deletion was used. Ownership evidence is retained in
`target/release-owned-volume-cleanup.json`.
The updated M6 wrapper was rerun: all three Redis security tests and its lifecycle
test passed again, with no new anonymous volumes remaining after cleanup.

## Changed files

- Dependency/security: Python manifest and `uv.lock`, fail-closed Chroma adapter,
  vector/profile tests, `docs/RELEASE_SECURITY_FINDINGS.md`.
- M7/Studio acceptance: API and two browser runners, M7 report/canonical addendum,
  and verified checklist status. Production policy/approval code is unchanged.
- Semantic retrieval: versioned dataset, local-only ONNX/pgvector harness and
  regression tests, semantic acceptance report.
- Packaging/licensing: Apache metadata in Python/Cargo/web manifests, exact
  package license copies, frontend notice generator/public notice and packaging
  report. Existing root license text is unchanged.
- Integration documentation: README, roadmap, security/technology guidance,
  ADR-045, dated M8/multi-provider notes, this consolidated report and plan.
- Disposable infrastructure: anonymous-volume cleanup in existing M4.6/M6 wrappers.

The pre-existing M9 proposal/harness/tests, Bedrock report changes, retry test
timing fix and `.agentrix/` data remain preserved. No Git staging was performed.

## Reproduction

Run from the repository root, using task-owned disposable services and the
existing startup instructions. Never reuse an unrelated database for tests.

```powershell
uv --cache-dir target/.uv-cache sync --locked --all-packages --all-extras
uv --cache-dir target/.uv-cache run --locked pytest -q -rs
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/python-sdk/src
uv audit --locked
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
$env:AGENTRIX_TEST_DATABASE_URL='postgres://agentrix_acceptance@127.0.0.1:26610/agentrix_test_release'
cargo test --locked --workspace -- --test-threads=1
cargo build --locked --workspace
cargo build --locked --workspace --release
cargo audit
./scripts/run_m62_acceptance.ps1 -Suite redis
./scripts/run_m46_distributed_stress.ps1 -SkipStress -RunPostgresRestartTest
```

Real Python process acceptance requires a coordinator built with `test-support`;
default-feature Cargo tests may overwrite the top-level executable. Copy tested
binaries to a stable target directory before using explicit
`AGENTRIX_COORDINATOR_BINARY` / `AGENTRIX_WORKER_BINARY` overrides. Run Cargo
builds and real-process tests serially on Windows to avoid executable locks.

```powershell
cargo build --locked -p agentrix-coordinator --features test-support
cargo build --locked -p agentrix-worker
New-Item -ItemType Directory -Force target/release-stable | Out-Null
Copy-Item target/debug/agentrix-coordinator.exe target/release-stable/
Copy-Item target/debug/agentrix-worker.exe target/release-stable/
$env:AGENTRIX_COORDINATOR_BINARY=(Resolve-Path target/release-stable/agentrix-coordinator.exe).Path
$env:AGENTRIX_WORKER_BINARY=(Resolve-Path target/release-stable/agentrix-worker.exe).Path
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL=$env:AGENTRIX_TEST_DATABASE_URL
uv run pytest -q -rs tests/test_durable_e2e.py
cd web
npm ci --no-audit --no-fund
npm run typecheck
npm run lint
npm test -- --run --maxWorkers=1
npm run build
```

The M6 Redis wrapper creates and removes its own labeled PostgreSQL/Redis
services; this run verified its lifecycle test and forged-hint matrix.
The dedicated restart test must use a fixed published host port, not Docker's
auto-reassigned port. For the trace-redaction companion, use the same wrapper
environment and `pytest tests/test_m46_security_regression.py -q`.

Dedicated M7, semantic-model setup, clean-install and browser reproduction is
specified in their linked reports. Model prefetch requires approval on a fresh
machine; the semantic harness itself uses local-files-only loading.

## Release recommendation and remaining gates

Local language, package, database/process, M7 and semantic-retrieval gates are
verified as scoped above. Do not declare stable v1.0: the full Rust audit remains red, grounded generation
has no local model evidence, and public-release operational/security decisions
are unresolved. Live Bedrock remains explicitly pending at the user's request;
no other cloud-provider acceptance was authorized in this initiative. Hosted CI
is excluded, not failed or silently assumed successful.

| Disposition | Capabilities / limits |
| --- | --- |
| Implemented and locally verified | Chroma removal/fail-closed compatibility, fourteen-scenario M7 acceptance, semantic retrieval, clean installs, license metadata/notices, frontend checks |
| Real local model verified | BGE/ONNX embeddings and pgvector retrieval; no hosted generation model |
| Unresolved | Inactive Rust RSA lockfile advisory; public security contact/retention policy; combined redistribution and compiled Rust notice review |
| Pending | Generation-groundedness without an installed model; live Bedrock explicitly kept pending by the user; unexecuted cloud live tests |
| Unsupported | Chroma extra/adapter execution; arbitrary remote effectful Python handlers; multi-user production authorization |
| Excluded | Hosted CI, registry publication, cloud infrastructure, commits and pushes |
