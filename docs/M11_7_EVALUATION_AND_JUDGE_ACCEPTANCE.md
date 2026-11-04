# M11.7 Evaluation and Judge acceptance

**Verdict: PASS � M11.7 local deterministic acceptance.** The browser-to-backend
workflow, persistence, physical API restart, security checks, Python/Rust/frontend
regressions, and authorized normal Git delivery were verified. Deterministic
fixtures do not establish live-provider quality or production readiness.

## Architecture and scope

The Evaluation Lab adds owner-scoped PostgreSQL dataset snapshots, generation
jobs, rubric revisions, judge observations, pairwise observations, and comparison
artifacts to the local Python Studio service. These jobs are separate from Rust
coordinator durable workflow runs. The coordinator validates the local operator
session; Studio obtains the owner from that authority and checks its CSRF token
for mutations. Browser-supplied owner identities are not an authority.

Dataset versions pin stable case IDs and canonical SHA-256 fingerprints. Jobs pin
the dataset ID and version, selected registered provider and model, prompt
template, generation parameters, and execution bounds. Editing a dataset must
create another snapshot rather than change the input to an earlier execution.
Rubric revisions likewise remain distinct from their historical judge results.

A model invocation can incur a remote effect before its response is durably
stored. A persisted claim must precede invocation; interruption or timeout cannot
establish that no request occurred. Such attempts require `OUTCOME_UNKNOWN`,
with no automatic repeat. Safe resume may execute only work that has not been
claimed. Explicit replacement must preserve prior attempt evidence. This is an
unknown-outcome contract, not an exactly-once claim.

Judge scores are fallible model judgments. Weighted scores normalize each
criterion's configured range to a common 0–100 scale. Repeated-judge summaries
must expose their valid observation denominator, invalid responses, and the
definitions of score agreement and pass stability. Reversing pairwise answer
positions tests order sensitivity; disagreement is not proof of universal model
bias. Missing relevance labels, verified price evidence, or other measurements
must remain explicitly unavailable.

The RAG bridge reads the original owner-scoped persisted RAG run,
including its answer, chunk/document references, citations, and retrieval
evidence. It must not silently retrieve a new evidence set when inspecting an
old run. Local deterministic provider fixtures establish execution plumbing,
storage, and UI behavior only.

## Required acceptance gates

| Gate | Current acceptance state |
| --- | --- |
| Dataset catalog, authenticated bounded CSV/JSONL import, edit, stable IDs, immutable versions and fingerprints, archive/delete | Verified by focused tests, development CSV/archive/delete probes, and browser version-history flow |
| Durable per-case generation, actual responses/failures, bounded concurrency/timeouts, cancel, safe resume, explicit unknown-outcome replacement | Verified by isolated PostgreSQL failure-boundary tests and authenticated 40-case cancellation/resume probe; browser completed two configured model jobs |
| Versioned configurable weighted rubrics, score ranges/thresholds/instructions/schema, raw/parsed judge observations and errors | Verified by focused contract/runtime tests and browser rubric v2/judgment records |
| Repeated judgments, mean/stddev/variance/agreement/pass stability/validity; reversed pairwise comparison | Verified by focused tests and real browser repeated-judge/pairwise flow |
| Original persisted RAG linkage and honest unavailable metrics | Verified by original-run RAG judge in development runtime and browser; user-provided labels are identified as such |
| Same-version cross-model output/score/latency/failure/token/cost comparison and versioned export | Verified by focused tests and browser saved comparison; cost remains explicitly unavailable without verified pricing |
| Authenticated owner-scoped endpoints and mutation CSRF enforcement | Dedicated HTTP and cross-owner tests pass; development unauthenticated, CSRF, invalid-ID, and owner-injection probes verified |
| Fully wired React evaluation and judge UI | Real browser M11.7 flow, post-restart history, and broader eight-test offline Playwright suite passed |
| Development backup, isolated migration/destructive tests, restart recovery | Backup, migrations 0022–0023, isolated recovery tests, and physical Studio API restart verified |
| Full real-browser dataset → generation → rubric → repeated judge → second model → comparison → RAG → reload/restart/history flow | Passed with persisted IDs rechecked after physical API restart |
| Python, Rust, frontend, Playwright, and dependency checks | Full Python/frontend suites, Rust checks, scoped M11.7 browser flow/restart, and broader eight-test offline Playwright suite passed; dependency audit findings recorded below |
| Development migration and running local services | Migrations 0022–0023 and local PostgreSQL/coordinator/Studio/frontend runtime verified |
| Acceptance evidence, limitations, and architecture decisions | Verified evidence and limits recorded here and in ADR-049; local functional gate passed |
| Authorized commit/push and remote verification | Normal push verified at `ee238ddf5cb0f82c727aac90bfa7fb4a62e2ce66`; local and remote HEAD matched. The final documentation follow-up is reverified in the delivery handoff |

## Database and runtime evidence

The development PostgreSQL instance is version 18.6 on loopback port 5433. The
pre-migration dump is the ignored artifact
`target/agentrix-dev/m117-pre-migration.dump`, **1,090,627 bytes**. No development
database reset is authorized or required by this work.

The isolated database `agentrix_test_m117`, owned by `agentrix_app`, has pgvector
0.8.7. The supported rebuilt SQLx coordinator successfully applied migrations
0020, 0021, and 0022. Migration 0022 adds nine owner-scoped evaluation tables.
Development migration 0022 was then activated through the same supported path.
The verified RAG table counts before and after were identical: chunks 5, corpora
5, collections 7, documents 5, ingestion jobs 5, and runs 2. Isolated test
connection values remain in ignored local environment files.

The local development runtime uses frontend 5174, Studio API 8766, coordinator
8081, and PostgreSQL 5433. The M11.7 browser flow ran against these services.
The Studio API process was physically stopped and restarted at
2026-11-04 17:50:04 UTC; the post-restart browser test read the same persisted
dataset, jobs, rubric, judges, pairwise result, comparison, and original-run RAG
judgment. The additional RAG-judge table belongs to migration 0023; applied
migration 0022 must not change.

The broader offline workflow checks use the existing remote execution mode and
authenticated worker control plane. A Rust worker advertises only the built-in
pure `json.identity` handler. A trusted Python worker advertises only
`python.agentrix.workflow_input`, `python.agentrix.prompt_template`, and
`python.agentrix.workflow_output`, each registered as pure. The Python worker
does not register `python.agentrix.llm_model_call`; these checks made no paid
provider calls or fabricated LLM results. Both worker runtimes were observed
healthy, and previously pending pure workflows completed. The development
environment, credentials, and database were preserved; a private ignored
`target/agentrix-dev/m117-worker-auth.env` overlay holds the added worker
authentication configuration.

During implementation, a RAG-judge table was appended to source migration 0022
after that migration had been applied. The coordinator checksum verification
identified the mismatch before final acceptance. Recovery must restore the exact
original migration bytes, verify the stored checksum, and place the additional
DDL in migration 0023. Rewriting the database checksum to accept modified SQL is
not an acceptable recovery. The byte-preserving split restored migration 0022
to 6,167 bytes and placed the 823-byte suffix in migration 0023. The restored
0022 raw-byte SHA-384 was verified equal to the development database's stored
checksum. Migration 0023 then applied successfully to the isolated and development
databases. Both stored checksums match the corresponding source bytes, and the
development RAG counts remain unchanged after migration 0023.

## Verification evidence

- The final full Python run with the coordinator's documented `test-support`
  feature passed **1,417 tests, with 6 skipped and 9 deselected**, in 240.53
  seconds. It includes the trusted pure-worker registry test.
  The isolated PostgreSQL test configuration was used; database tests were not
  counted as passes through skips. The final log is the ignored
  `target/m117-pytest-delivery.log`. An earlier configured full run passed
  **1,416 tests, with 6 skipped and 9 deselected**, in 272.29 seconds before
  that worker test was added.
- The full frontend Vitest suite passed **316 tests across 42 files**. Frontend
  TypeScript, ESLint, and build checks also passed. The scoped real-browser
  M11.7 flow passed in 47.4 seconds and the gated post-restart same-ID history
  check passed in 30.4 seconds. A broader offline Playwright run passed all
  **8 tests in 1.1 minutes**, including dependent Rust/Python workflow and
  workflow-builder DAG execution. The verified log is ignored
  `target/m117-browser-regression-verified.log`.

- A later full Python run reported **1,413 passed, 1 failed, 6 skipped, and
  9 deselected** in 260.49 seconds. The failure was the existing durable
  PostgreSQL acceptance test receiving `invalid_workflow` from a coordinator
  binary built without its required test-support feature. This is a failed
  full-suite run; the documented feature-correct rebuild and 1,416-pass rerun
  above supersede it.
- A focused Evaluation Lab run against isolated PostgreSQL passed **56 tests
  in 6.88 seconds** after import validation and source-job guard changes. A
  subsequent isolated PostgreSQL source-job guard test run passed **2 tests in
  3.68 seconds** with the final stable-source predicate; the configured full
  Python run above includes that predicate. These focused results supersede
  the earlier 42-test snapshot.
- Repository Ruff lint passed, Ruff format reported **470 files already
  formatted**, and mypy reported **no issues in 145 source files** on the
  current Python tree. Logs are retained under ignored `target/` artifacts.
- Authenticated development archive/delete exercised dataset
  `0ada0f47-153d-4571-b4cf-e864e265f9c2`: archive returned 204, editing the
  archived snapshot returned 409, delete returned 204, and a subsequent read
  returned 404. The development cancellation/resume, CSV import, security,
  and original-run RAG judge evidence is retained in ignored
  `target/agentrix-dev/m117-*-evidence.json` and
  `target/agentrix-dev/m117-security-runtime.json` artifacts.

- A full Python run during concurrent compilation reported **1,336 passed,
  2 failed, 26 skipped, and 9 deselected** in 263.90 seconds. The two failures
  were pre-existing timing-sensitive local-provider marker and telemetry
  shutdown tests. Their focused rerun passed **2 tests** in 3.80 seconds without
  code changes. This earlier run is superseded by the configured full suite.
- The first focused Evaluation Lab snapshot reported **4 passed and 1 failed**
  in 10.05 seconds. Its failure was test cleanup attempting to delete a dataset
  referenced by a job. The later 56-test focused run supersedes it.
- Rust formatting and Clippy passed in the host environment with bounded build
  parallelism. An initial PostgreSQL integration run had **35 passed and
  1 failed** in 30.40 seconds: its fresh-schema test found the already migrated
  public ledger through `search_path`. A separate unmigrated Rust test database
  was required; the assertion was not weakened. The subsequent full workspace
  run with frozen migrations 0022–0023
  and a separate PostgreSQL test database passed **266 tests, with 0 failures
  and 16 ignored**, across 34 test-result summaries. A separate supported
  process run passed **12 additional tests** (eight fault cases and four worker
  cases). Four Redis-dependent ignored cases remain unexecuted in this check.
  Final Rust formatting, Clippy, and workspace build passed with migration 0023.
- The authenticated HTTP/contract focused host run passed **4 tests**, with
  **2 deselected**, in 3.02 seconds. This supersedes the earlier sandbox
  temporary-directory error and does not replace the full Python suite.
- `uv audit --locked` reported no known vulnerabilities across **99 packages**.
- A locked workspace sync including all extras succeeded, and CLI help passed.
- The focused schema and import suite passed **26 tests** in 3.79 seconds using
  the existing project interpreter. This does not replace the final Python run.
- A controlled enum-guard mutation caused **4 expected failures**; after exact
  byte restoration the focused run passed **8 tests, with 14 deselected**.
- A later focused schema run passed **22 tests**, including recursive enum
  comparison that distinguishes JSON booleans from numbers while preserving
  numeric equality. Ruff lint and formatting checks passed for that schema slice.
- The final Cargo audit reported the existing `rsa 0.9.10` advisory
  `RUSTSEC-2023-0071` in the lockfile graph. This audit is not clean; no advisory
  suppression or unrelated dependency change was applied. The current workspace
  inverse dependency query printed no active path to `rsa`; this does not cover
  every possible feature configuration.
- The full npm audit reported **12 moderate entries**, with no high or critical
  entries, across 319 dependencies (64 production). The entries propagate the
  minimatch advisory `GHSA-g3hv-75wg-m249` through the development lint toolchain.
  Suggested automatic fixes include major-version downgrades; no forced audit
  remediation was applied. This audit is not clean.
- Dedicated requests through the running frontend, Studio API, and coordinator
  verified a missing session returns 401, missing and invalid mutation CSRF
  tokens return 403, a malformed path UUID returns 422, and an extra injected
  owner field returns 422. These checks used the accepted browser Origin;
  they do not establish cross-owner isolation for every resource type.
- An authenticated development CSV import returned 201 and a subsequent read of
  its immutable v1 snapshot succeeded. Dataset
  `39f0ae4e-232d-45ad-9922-ba71e4009edf` retained cases `csv-one` and `csv-two`
  with fingerprint
  `b8c09e02325f15c58d6bacda3345393e39e67df4cb2643c71324749ce08cd424`.
- A focused host run against the isolated PostgreSQL database passed **42 tests**
  in 6.64 seconds before subsequent formatting and validation changes. This is
  intermediate evidence superseded by the later 56-test focused run.
- Actual authenticated generation cancellation and explicit resume used job
  `57b7f856-2677-4bba-911d-144a6fc5be71`: cancellation preserved 37 unclaimed
  cases after three completed calls. Explicit resume completed all 40 cases
  with 40 persisted attempts and no duplicate case invocations.
- Actual RAG judgment `080a1596-a340-4a68-8536-01136f704d37` returned 201 and
  reached `COMPLETED`, retaining original run
  `1db1e4bb-2980-42af-8094-e0ec94a48dd7` and its persisted retrieved chunk.
  User-provided relevance labels were accepted as JSON and yielded precision
  and recall of 1 with `USER_PROVIDED_RELEVANCE_LABELS` provenance. Five configured
  criterion assessments were present. This validates metric calculation and
  storage with deterministic fixture judgments, not semantic model quality.
- Earlier sandbox checks encountered host-network/cache restrictions; their
  failures are not counted as passes. Host PostgreSQL verification uses the
  isolated environment rather than treating skipped database tests as success.

## Browser and restart record

The real browser created dataset `61ab9195-8798-4c35-b0d2-b1fc93396041`,
edited it to version 2 with fingerprint
`20f53c69d28ac5203a67a413f13e1820b9049c9ac0b6d6e74a76bff6c3afa0a1`,
and completed generation jobs `a2144e8d-80d5-49a0-abdf-a21f39135267` and
`05179039-a609-42e8-9240-01414b2bb655` with two local fixture models. It
created rubric `d186ae3b-e941-4e08-bb50-77b60699d0c3` version 2, preserving its description
across creation, selection of v1, and editing to v2; judge
records `d1fb7572-7345-4e94-a8de-e7bfa0d55b3a`,
`7850b22e-771c-4b69-8e21-5a7320f284bc`, and
`6c9796bf-fbc7-4d1e-9a14-e0dcd99bf826`; pairwise record
`ee3cbf34-48e6-40e2-8c33-edb7ca852e0d`; and saved comparison
`19816a6a-0929-4e55-8a37-0fb835d0c8a0` with schema version 1.

The browser also judged original persisted RAG run
`1db1e4bb-2980-42af-8094-e0ec94a48dd7` as RAG judge
`92d9577c-8742-4ec7-af38-8033a89dfa91`. Its retrieved chunk and citation
remain linked to the original answer. User-provided relevance labels yielded
precision and recall of 1 with explicit label provenance. The configured
context-relevance criterion was recorded as a model judgment; unconfigured
criteria remained unavailable. This is deterministic fixture evidence, not a
semantic quality claim.

The ignored `target/m117-browser/evidence-before-restart.json` copy and
`target/m117-browser/evidence.json` have identical SHA-256 hashes
`0d3cf5d9d98e398b377ed46864425bb6b54f492d24b1c7be01c63acf55752ed8`.
Post-restart browser screenshots of the saved comparison and judge/RAG history
are under ignored `target/m117-browser/screenshots/`. Private logs and images
remain under ignored `target/`; this report contains no credentials.

## Delegation and review

Final architecture and security review used GPT-6 Sol at the user's request;
implementation used GPT-6 Luna. Sol reported no remaining scoped architecture
or security blocker. After delegate usage limits prevented further agent turns,
the coordinating assistant completed the remaining evidence verification,
documentation, and authorized Git delivery using the available model.

## Git delivery

Validated implementation commits `5f3a530`, `a9871c3`, `b228c89`, and
`63d2093`, plus acceptance report commit `ee238dd`, were pushed normally to
`origin/main`. `git ls-remote origin refs/heads/main` matched local HEAD
`ee238ddf5cb0f82c727aac90bfa7fb4a62e2ce66` after the push. No force push or
history rewrite was used. The final documentation recording this result is
committed and its remote HEAD rechecked before the handoff.

Staged backend, frontend, launcher, and report files were scanned for credential
patterns. No credentials, database dumps, private environment files, or generated
browser artifacts were staged. The two original untracked
`.agentrix/studio/campaign-injection/` and `.agentrix/studio/rag-lab/` directories
were preserved. The tracked worktree was clean at remote verification.

## Current limitations

Hosted CI results are not claimed by this local acceptance.
Paid provider calls were not used for this acceptance. Deterministic fixture
scores do not establish semantic RAG quality, judge correctness, provider
reliability, or production readiness. The Rust lockfile RSA advisory and npm
development lint dependency advisory remain recorded audit findings.
