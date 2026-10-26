# M7 Policy Enforcement and Durable Approval Implementation Plan

**Status:** Authorized implementation in the current checkout. No M8 work.

## Roadmap reconciliation

- M5.1 and M5.2 are the only defined M5 increments. Their acceptance reports
  record local technical acceptance with real PostgreSQL/process/browser and
  regression evidence. Mark the defined M5 scope locally accepted.
- `docs/M5_3_ACCEPTANCE.md` confirms M5.3 had no approved roadmap scope. Record
  that it was never an approved milestone; do not mark it complete or create
  requirements for it.
- M7 is authorized by the user request and is defined below in `ROADMAP.md`.

## Design contract

- A policy is an immutable versioned workflow snapshot containing exact
  `handler_id` rules with `ALLOW`, `DENY`, or `REQUIRE_APPROVAL` and an explicit
  default. No policy preserves legacy behavior; a policy with no matching rule
  uses its default, whose recommended safe default is `DENY`.
- Approval binds to workflow, step, operation key, handler, effective persisted
  input, policy ID/version/content fingerprint. The coordinator derives the
  binding from PostgreSQL data.
- `WAITING_APPROVAL` blocks claim allocation and consumes no attempt. The
  coordinator validates an approved, unexpired, still-matching request in the
  same transaction as claim/start fence validation. A started operation may
  complete after approval expiry; a later retry must be reauthorized.
- Approval is permission to attempt; M6 idempotency/reconciliation and
  ambiguous-effect semantics remain unchanged.
- One local operator credential is provisioned explicitly by CLI. Generate a
  high-entropy token once; store only a domain-separated verifier and random
  credential ID in PostgreSQL. The actor is derived from verifier lookup, never
  request JSON. Verify Bearer credentials in constant time. Missing authority
  makes policy writes and decisions unavailable and protected claims remain
  blocked; legacy unprotected work continues.
- Browser credential remains in tab memory only; no browser persistent storage,
  URL, query cache, Vite-injected secret, or automatic decision POST retry.

## Requirements-to-tests matrix

| Requirement | Planned implementation | Required evidence |
|---|---|---|
| Legacy compatibility; deterministic versioned policy | Typed strict policy schema on workflow creation; exact handler matching | Rust and Python allow/deny/default/unknown-version/duplicate/unknown-field tests; legacy workflow regression |
| Immutable stable binding | Canonical versioned fingerprint from persisted workflow/step data | Changed input, handler, policy revision, workflow/step, and operation key tests invalidate prior authorization |
| Durable approval lifecycle | PostgreSQL migration with request/decision/audit rows and transactional states | DB expiry, duplicate/idempotency, conflicting concurrent decisions, cancellation, restart, and history tests |
| Coordinator boundary | Gate before attempt/dispatch; revalidate binding and fence at start | Local and remote claims blocked; start stale-fence tests; no retry-budget consumption; coordinator and worker restart |
| Local operator authority | Explicit setup/rotation CLI, verifier lookup, separate middleware and actor | Valid/missing/wrong/worker token, spoofed actor, unconfigured authority and redaction tests |
| APIs | Versioned bounded pending/detail/history/policy and authenticated decision routes | HTTP contract, auth-before-lookup, conflict, pagination, no-store, safe-error and no-secret tests |
| Frontend | Memory-only token UX and persisted approval queue/detail | Frontend tests and real browser against process/DB; disconnect/reconnect reads persisted state |
| Effect safety | Existing M6 operation recovery semantics retained | Rejected/expired/stale requests produce zero provider calls; lost-ack/idempotent recovery counts preserved |
| Distributed recovery and cancellation | Durable state and fence-aware transactions | Coordinator/worker restart, stale generation, retry, pending cancellation scenarios |
| Release/readiness gates | Record separately in acceptance report | Fresh locked dependency audit, actual CI status, explicit production-readiness status |

## Ownership and sequence

1. Record this plan, ADR-040, and the roadmap amendment before implementation.
2. Implement disjoint backend policy/API contract, persistence schema/repository,
   operator authority, frontend, and Python SDK workstreams. The primary agent
   integrates route and runtime boundaries and controls shared acceptance.
3. Run focused tests as each contract lands, then disposable PostgreSQL/Redis
   real-process and browser acceptance, the M6 dispatch recovery regressions,
   and full Rust/Python/frontend checks.
4. Run independent security/acceptance review against the diff and evidence;
   fix findings before deciding technical acceptance.
5. Publish `docs/M7_APPROVAL_ACCEPTANCE.md`, update remaining required docs,
   and set only evidence-supported roadmap status.

## Boundaries

No hosted identity, multi-user RBAC, tenant security, arbitrary policy code,
remote effectful Python handlers, new backend, exactly-once claims, M8 scope,
commit, or push. Release-security approval, hosted CI, and production readiness
remain separate gates.
