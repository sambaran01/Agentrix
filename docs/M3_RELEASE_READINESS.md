# M3 Release Readiness — M3.6 Audit

**Audit date:** 2026-10-24
**Verdict:** **READY WITH DOCUMENTED LIMITATIONS — M3.6 complete locally; hosted CI pending.**
**Scope:** Local M3.1–M3.6 Rust/PostgreSQL coordinator and Python durable client; no M4 implementation.

## Summary

The local implementation has broad Rust/PostgreSQL coverage, a real Python →
Rust → PostgreSQL acceptance path, actual coordinator process-kill recovery
tests at three high-risk boundaries, clean Python wheel installations, and a
measured local latency baseline. The audit also tightened generic repository
transitions so they cannot bypass dedicated cancellation, worker completion,
or resolution transactions.

The previously missing crash window “workflow creation committed, coordinator
terminated before the HTTP response” is now exercised by a test-support-only
hook and actual child-process termination. The test verifies the server did
not acknowledge creation and that the pending workflow remains queryable after
restart. Python client tests separately verify the transport error maps to an
ambiguous submission rather than a definite failure. The local M3.6 acceptance
criteria pass; hosted CI remains unverified, and this is not production
certification.

## Verified environment and results

Environment used: Windows 11 (`10.0.26300`), Python 3.12.10, uv 0.13.5,
Rust/Cargo 1.99.0, PostgreSQL 18.6. The uv executable was available from a
temporary isolated uv-tool installation; no global Python installation was
modified. PostgreSQL tests used the local loopback server and dedicated
`agentrix_test` database; Python end-to-end tests used a separate task-owned
disposable database. Rust test helpers reject database names outside the
`agentrix_test` prefix and create per-test schemas.

| Check | Local result | Evidence/notes |
|---|---|---|
| `uv sync --locked --all-packages --all-extras` | PASS | Locked workspace and extras resolved. |
| `cargo fmt --all -- --check` | PASS | Rust formatting check. |
| `cargo clippy --locked --workspace --all-targets -- -D warnings` | PASS | Full workspace, all targets. |
| `cargo test --locked --workspace` | PASS | 97 Rust unit/integration tests against PostgreSQL. |
| `cargo build --locked --workspace` | PASS | Locked Rust workspace build. |
| `cargo test ... process_kill_ ...` | PASS | 3 actual child-process termination/recovery tests. |
| `uv run ruff check .` | PASS | Python lint. |
| `uv run ruff format --check .` | PASS | 123 Python files. |
| `uv run mypy packages/python-sdk/src` | PASS | Python SDK typing. |
| `uv run pytest` | PASS | 318 passed, including the real durable E2E test. |
| Installed SDK E2E (`tests/test_durable_e2e.py`) | PASS | Python client, real coordinator executable, PostgreSQL, Rust handlers. |
| Clean wheel: core / durable / all extras | PASS | Three fresh Windows virtual environments; `pip check` clean; installed console script and optional imports checked. |
| `uv audit --locked` | PASS | No known vulnerabilities reported for 58 locked Python packages at audit time. |
| `cargo audit` | WARNING | `RUSTSEC-2023-0071` is present in the lockfile graph through SQLx's optional MySQL dependency; no active dependency path exists with the current disabled-default-feature configuration. CI carries a scoped ignore; this must be revisited if features change. |
| Hosted GitHub Actions | NOT VERIFIED | No successful hosted workflow evidence was available. |
| Real post-create/pre-response process crash | PASS | Test-support coordinator commits, pauses before response, is killed, then restarts; no success acknowledgment is observed and the `PENDING` workflow is queryable. |

The exact final commands must be rerun after any code change. The table records
the actual local run results for the current audit changes; hosted CI is not
inferred from workflow configuration.

## Crash and failure evidence

| Boundary | Evidence | Result/limitation |
|---|---|---|
| Before workflow creation commit | PostgreSQL transaction rollback integration coverage | A partial workflow is not persisted when creation fails before commit. No forced process kill inside the transaction. |
| After workflow commit, before HTTP response | `process_kill_after_workflow_commit_leaves_submission_ambiguous_and_durable` | Actual process kill after observing the committed DB row; caller gets no `201`, and restarted service reads the persisted workflow. Client-level timeout classification is additionally covered by `tests/test_durable_client.py`. |
| Before claim | PostgreSQL eligibility/claim integration coverage | No work is claimed when unavailable/ineligible; no dedicated process kill at this instant. |
| After claim, before handler invocation | Lease-expiry/pre-invocation recovery tests | Attempt/fence evidence is retained; test is controlled repository/worker failure, not a coordinator kill at that exact instruction. |
| During handler execution | Child coordinator process is terminated while a step handler is active | After lease expiry, a replacement coordinator reclaims with a higher fence and new attempt; the step completes. |
| After confirmed external-operation evidence, before result persistence | Child coordinator process is terminated after ledger evidence commits and before handler result | Recovery completes from confirmed-applied evidence; no repeated operation is observed. This does not prove safety for providers that violate their idempotency contract. |
| During heartbeat | PostgreSQL lease renewal/loss and stale-fence integration coverage | Renewal and stale commit rejection are tested; no process kill exactly inside heartbeat transaction. |
| During retry scheduling | PostgreSQL retry transaction, eligibility, backoff, cancellation, and exhaustion coverage | Retry schedule is durable within tested paths; restart-at-every-instruction is not separately process-killed. |
| During reconciliation | PostgreSQL reconciliation and version-conflict coverage | Conflicting/stale evidence is rejected; not every reconciliation instruction is process-killed. |
| After result commit, before acknowledgment | Coordinator restart and completed-step persistence coverage | Persisted results remain queryable and completed steps are not rescheduled; exact kill between commit and acknowledgment is not separately injected. |
| During cancellation | Rust and Python/Rust/PostgreSQL cancellation coverage | No subsequent step is claimed in tested cancellation flow; a process kill at each cancellation instruction is not tested. |
| During shutdown | Bounded graceful-shutdown test and coordinator restart/recovery coverage | Active work may remain leased until expiry; shutdown is bounded, not a hard cancellation guarantee. |

The three process-kill tests are real process termination, not normal
exceptions. Other entries are database-backed transaction, controlled
worker/task failure, or restart tests and are labeled accordingly.

## State-machine and concurrency findings

- Fixed a confirmed transition bypass: generic repository calls could request
  cancellation or terminal transitions that should use specialized paths.
- Generic workflow metadata transition is now limited to `PENDING → RUNNING`;
  generic step transition is limited to `PENDING → RUNNING`.
- Dedicated cancellation, lease-fenced completion/failure, and
  version-checked resolution remain transactional and append event evidence.
- Workflow completion validates child-step terminal evidence; a worker result
  cannot replace confirmed-applied operation evidence with an ambiguous state.
- Row locking and fencing remain the concurrency controls; in-memory locks are
  not treated as durable authority.
- PostgreSQL tests cover claims, leases, retries, event consistency,
  cancellation, version conflicts, rollback, and restart. The suite does not
  prove correctness under every possible PostgreSQL/network fault schedule.

## Security findings and limits

- **P0:** none identified in the audited scope.
- **P1 fixed:** generic transition APIs could bypass dedicated lifecycle
  enforcement. Regression tests now reject direct cancellation and terminal
  workflow/step transitions.
- **P2 residual:** RustSec reports `RUSTSEC-2023-0071` in the lockfile graph via
  SQLx's optional MySQL driver. Current SQLx config disables default features
  and `cargo tree -i rsa` shows no active path. CI uses a narrow explicit audit
  ignore; re-evaluate before enabling any SQLx MySQL feature.
- **P2 accepted boundary:** the unauthenticated coordinator relies on
  loopback-only binding. Same-host processes can access it; do not expose it
  remotely before authentication and authorization exist.
- **P2 residual:** locally stored workflow payloads and evidence are not
  comprehensively secret-scanned, encrypted, or signed. Field-name redaction is
  incomplete by design.
- **P3 release gates:** hosted CI evidence, a license, a security contact/private
  reporting path, and an approved data-retention/privacy policy remain pending.
- PostgreSQL remains authoritative; HTTP stays loopback-only and unauthenticated.
  Local users/processes with access to the host can call it.
- Rust handlers are trusted code. External effects may happen more than once
  after ambiguous outcomes unless the provider honors a stable idempotency key
  or the operation is reconciled. Exactly-once external execution is not
  guaranteed.
- Inputs, outputs, and reconciliation evidence may contain secrets. Sanitized
  errors and hidden metadata reduce leakage but do not provide comprehensive
  secret detection, encryption, artifact signatures, or multi-tenant isolation.
- `uv audit` is point-in-time and cannot establish future dependency safety.
- A license, security contact/private vulnerability-reporting path, and
  approved data-retention/privacy policy remain public-release gates.

## Packaging and cross-language evidence

Built the SDK wheel and installed it into fresh environments for core,
`agentrix[durable]`, and all configured extras. The core environment exposed
the installed `agentrix` console script and did not import HTTPX, LangGraph, or
OpenAI. The durable environment imported `AsyncDurableClient`; the all-extras
environment imported the optional integrations. `pip check` passed in each.

The real E2E path ran the coordinator with test-support Rust handlers against a
dedicated PostgreSQL database. Python submitted a three-step workflow, read
persisted outputs/events/attempts, exercised coordinator restart, unknown
handler failure, ambiguous external-operation state and version conflict,
resolution with explicit evidence, and cancellation before a successor claim.
This does not mean arbitrary Python agents execute in Rust.

## Local performance observation

Measured with `scripts/m3_performance_baseline.py`, 25 sequential workflows,
3 `json.identity` steps each, local Rust coordinator on `127.0.0.1:18080`, and
local PostgreSQL 18.6 on `127.0.0.1:55432` (Windows 11, Python 3.12.10):

| Operation | p50 ms | p95 ms |
|---|---:|---:|
| Workflow creation HTTP | 10.539 | 15.223 |
| First step claim | 165.717 | 200.817 |
| Handler through result commit | 9.044 | 20.878 |
| Event retrieval HTTP | 5.852 | 7.901 |
| Three-step end-to-end workflow | 442.103 | 505.425 |

These are a small local sample, not a production benchmark, capacity estimate,
or CI performance gate. Local scheduler polling dominates the simple handler's
end-to-end time in this setup; no optimization is inferred from this sample.

## Remaining blockers and M4 prerequisites

1. Obtain hosted CI evidence; local workflow configuration and tests do not
   establish a green GitHub Actions run.
2. Revisit the RustSec ignore by eliminating the unused optional dependency
   path or documenting a reviewed, time-bounded exception.
3. Before public release, decide license, vulnerability-reporting contact,
   privacy/retention policy, and operational database backup/restore practice.

M3.6 acceptance is complete locally and M4 remains not started. Before any
production exposure, additionally require authenticated authorization for
remote access, a reviewed threat model, backup/restore drills, and an
operator-owned secrets/retention policy.
