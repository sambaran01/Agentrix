# M7 — Local Authorization, Policy Enforcement & Durable Human Approval

**Status (2026-10-28):** M7 technical acceptance passed locally after the authenticated real-browser approval/reconnect scenario. See the dated addendum below and [release M7 acceptance](RELEASE_M7_ACCEPTANCE.md). Release-security approval, hosted CI, and production readiness are separate gates. Historical evidence and pending status below reflect the earlier 2026-10-26 review.

## Threat model and local operator identity

Loopback access does not authorize a human decision. The selected design is ADR-040 in `docs/DECISIONS.md`: explicit `operator-credential setup|rotate`, one-time display of a high-entropy `agx_op_v1_` credential, PostgreSQL persistence of a domain-separated verifier/credential ID/generation, constant-time verification, actor identity derived from the persisted record, and a worker credential that remains separate. Missing authority fails closed for protected workflows and decisions. The browser holds the operator secret in memory only; the local Vite proxy never injects it.

This is possession-based single-operator local authorization. It is not hosted identity, multi-user RBAC, tenant isolation, MFA, or protection from a compromised local account/database administrator. The coordinator and console remain loopback-only.

## Policy semantics

Schema version 1 is a bounded data-only policy: policy ID, positive revision, explicit default, and unique exact handler-ID rules with `ALLOW`, `DENY`, or `REQUIRE_APPROVAL`. Exact rules override the explicit default; there is no arbitrary expression evaluator. Unsupported versions, malformed identifiers, unknown fields, duplicate rules, and over-limit policies fail closed. Workflows without policy preserve the legacy behavior.

The operation binding covers workflow ID, step ID, stable operation key, exact handler identity, effective persisted step input, policy ID/version, and canonical policy fingerprint. A changed handler, input, operation key, or policy invalidates the prior binding. Current leases, worker-registration generation, and fencing are separately checked at handler start.

## PostgreSQL schema and lifecycle

Migration `0010_policy_approval.sql` adds the immutable workflow policy snapshot; `WAITING_APPROVAL`; singleton operator authority; approval requests; append-only approval events; and immutable per-attempt authorization receipts. Requests move through `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, or `SUPERSEDED`. Decision writes lock the workflow, step, authority, and request and use an expected version plus a decision ID/fingerprint. Identical retries are idempotent; conflicting decisions conflict. Expiry, changed bindings, cancellation, and retries are persisted; PostgreSQL remains authoritative across process restarts.

## Coordinator APIs and console behavior

Policy-bearing `POST /v1/workflows` requires the operator credential. Authenticated no-store APIs are `GET /v1/approvals`, `GET /v1/approvals/{id}`, `GET /v1/approvals/{id}/history`, `POST /v1/approvals/{id}/approve`, `POST /v1/approvals/{id}/reject`, and `GET /v1/workflows/{id}/policy`. Approval decision bodies contain only `decision_id` and `expected_version`; actor identity is not caller-controlled. Protected external-operation resolution also requires operator authentication.

The console provides pending and historical queues, persisted details/transitions, policy reason, expiry/invalidation, and separate stages for approval, dispatch, completion, and external effect outcome. Decision submission is not automatically retried. The UI deliberately omits raw step input and authorization fingerprint values to avoid exposing secrets; an operator must review the trusted workflow definition separately. This limits what the approval screen alone can communicate about operation semantics.

## Requirements-to-tests matrix

| Requirement | Implementation | Verification evidence |
|---|---|---|
| Legacy no-policy compatibility | Optional policy field and existing legacy creation/execution path | Full Rust workspace: 215 passed, 0 failed, 16 ignored; Python: 485 passed, 0 failed |
| Strict deterministic policy | Rust `policy.rs`; Python durable policy models | Rust policy/API tests and the complete Python suite passed |
| Durable request and decisions | Migration 0010 and PostgreSQL repository transactions | Disposable PostgreSQL approval suite: 9 passed, 0 failed |
| No handler dispatch before authorization | Claim/start authorization gate and persisted receipt | Approval persistence tests and real worker/coordinator process acceptance passed |
| Credential-authenticated decisions | Explicit CLI provisioning; operator middleware; actor from credential | Credential/API/process checks passed; missing, invalid, forged, duplicate, and conflicting submissions covered |
| Duplicate/concurrent decisions | Decision fingerprint, expected version, transactional row locking | Approval PostgreSQL suite passed, including concurrent conflicting decisions |
| Expiry/change/cancellation/restart | Durable status transition and fencing-aware claim/start revalidation | Approval PostgreSQL suite and real process restart/cancellation tests passed |
| Stale worker generation cannot reuse approval | Fenced remote claim/start/result authorization bound to registration generation | Real-process stale-worker case: a protected approved operation was assigned under generation 1; after generation 2 registered, stale start and result both returned conflict; PostgreSQL retained one attempt with no handler-start receipt or external-operation record |
| Effect idempotency/reconciliation | Existing M6 operation semantics preserved | Protected provider cohort: 10 approved requests, 11 calls, 10 committed effects, 1 lost acknowledgement, 1 idempotent replay; rejected, expired, forged, missing-credential, and invalid-credential cases caused no additional calls; all starts had matching approved receipts |
| Browser persisted state/reconnect | React approval routes and authenticated operator API client | Browser loaded `/approvals` against the live loopback coordinator and showed it ready; credential is intentionally unconfigured, so authenticated persisted approval/reconnect interaction remains pending user handoff |
| Secret and trust boundaries | No-store responses, redaction, loopback proxy allowlist, memory-only token | Full Rust/Python/frontend checks and independent source review passed; final review confirms the authenticated browser scenario is the remaining technical evidence gate |

## Real-process evidence

The ignored Rust worker-process suite passed **4/4** against disposable PostgreSQL, including the M7 approval/restart case: policy-bearing workflow creation rejected missing/invalid credentials, forged actor input was rejected, the request remained pending with zero attempts across coordinator and worker restarts, authenticated approval dispatched and completed, duplicate decision replay was idempotent, conflicting decision returned conflict, and cancellation superseded a pending request. The added stale-generation case claimed a protected approved operation with generation 1, re-registered generation 2, and confirmed stale start and result submissions both conflicted while the persisted attempt count stayed one, `handler_started_at` remained null, and no external-operation record existed. Remote workers advertise only pure handlers, so this check does not claim external provider invocation coverage. The full M6 recovery process regression also passed **8/8 fault-injection cases** and **3/3 worker-process cases**.

The M7 protected provider cohort passed using a separate loopback provider process and disposable PostgreSQL. Ten protected requests remained pending/unstarted during the pre-approval observation window; the provider audit count did not change. Separate negative cases verified that forged actor input (400), missing and invalid credentials (401), authenticated rejection, and expiry left the provider invocation and committed-effect counts unchanged. Rejection and expiry were persisted with their matching audit events; forged/missing/invalid submissions left the request pending and unstarted. Duplicate decision replay succeeded without duplicating effects, while conflicting decisions were rejected. All handler-start records referenced the matching approved request/policy/input receipt with the approval event preceding `handler_started_at`. The run completed 10 workflows using 11 provider invocations, 10 committed effects, one lost acknowledgement, and one idempotent replay. The lost acknowledgement recovered after coordinator restart; its operation committed once. The raw M7 report and provider audit are in `target/distributed/m7-approval-effect-cohort.json` and the sibling `.provider-audit.jsonl`; existing M6 artifacts were not overwritten.

## Security tests and findings

The full Rust workspace suite passed **215 tests, 0 failed, 16 ignored**; the database-gated M7 approval suite passed **9/9** and the explicitly invoked worker-process suite passed **4/4**. M6 fault-injection regressions passed **8/8**. The M7 provider cohort's positive and negative scenarios all passed. The full Python suite passed **485/485**; `ruff`, format, and mypy passed. The frontend suite passed **126 tests across 21 files**, with typecheck, lint, and production build passing. `cargo fmt`, clippy with warnings denied, release build, and `git diff --check` passed. Independent review findings were fixed: dispatch-status wire fields, PostgreSQL policy-version bounds, operator credential rotation races, bounded expiry scans, Python loopback-origin enforcement, and retry dispatch history.

The live browser preview at `http://127.0.0.1:5173/approvals` connects to a loopback coordinator backed by a task-owned disposable PostgreSQL 18.6/pgvector container. It shows **Coordinator ready** and requires a locally provisioned operator credential before displaying approval data. Browser reconnect and authenticated decision behavior have not been exercised because credential entry must remain with the local operator.

## Limitations

The feature is local and single-operator only. It does not sandbox trusted handlers, protect against a compromised local user, provide multi-user separation, or establish universal exactly-once effects. The approval page omits raw operation inputs, so it is not a substitute for reviewing the trusted workflow source. Remote effectful Python handlers remain unsupported. A valid approval means only permission to attempt the specific bound operation.

## Release-security, hosted CI, and production readiness

- **Release security:** `uv audit --locked` found 8 advisory records across four unique ChromaDB advisories: `PYSEC-2026-311`, `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`. The audit reports no fix versions; PyPI's latest listed ChromaDB release is 1.5.9 and the advisories mark it affected. No dependency was suppressed, removed, or risk-accepted.
- **Hosted CI:** unverified until actual hosted runs pass.
- **Production readiness:** not assessed; requires a separate operational and security review.

## Technical acceptance at the 2026-10-26 review

**Pending.** Mandatory backend, provider-effect, real-process restart, security-negative, and local regression evidence is green. The remaining gate is authenticated browser inspection/decision/history and reconnect against persisted approval data after the local operator provisions a credential. The console is live and coordinator-ready, but the approval authority is intentionally unconfigured. No M8 work is included.

## 2026-10-28 release acceptance addendum

The authenticated browser gate is now verified. A disposable local PostgreSQL 18.6/pgvector and Redis stack ran a coordinator, Rust worker, Python worker, Studio API, and Vite UI on loopback. The operator credential was provisioned through the existing CLI and kept only in process memory. The live API harness passed pending/no-attempt, authorized decision, rejection, missing/invalid/forged authority, duplicate/conflicting decision, audit, and sensitive-marker checks. An isolated real Edge browser approved a pending Python step, observed handler start/completion and audit history, then reloaded and reauthenticated to recover the persisted `APPROVED` state. Windows CUA activation timed out, so installed Playwright controlled an isolated Edge profile; no user browser profile was accessed.

Fresh real-process tests passed **4/4**, including pending approval across coordinator/worker restart and stale worker-generation fencing. A fresh protected provider cohort passed with **10 approved/completed workflows, 11 provider invocations, 10 committed effects, zero duplicate committed effects, one lost acknowledgement, and one idempotent replay after coordinator restart**. All starts had matching approved authorization receipts; negative approval cases caused no additional provider calls. The M7-owned process logs had no match for the generated secret marker or versioned credential prefix. The full 14-scenario matrix, exact commands, IDs, topology, and limitations are in [release M7 acceptance](RELEASE_M7_ACCEPTANCE.md). M7 technical acceptance is **passed locally**.

The earlier Chroma audit finding above is historical. The current locked Python audit resolved 100 packages, audited 98, and found zero known vulnerabilities after Chroma removal. The refreshed Cargo audit still reports the inactive optional SQLx MySQL `rsa 0.9.10` advisory `RUSTSEC-2023-0071`; the active tree has no RSA. No advisory was suppressed. The separate release-security gate remains open for the consolidated disposition. Hosted CI and production readiness remain unverified.
