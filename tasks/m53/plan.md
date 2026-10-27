# M5.3 Roadmap Scope Audit and Execution Hold

**Status:** Blocked on a milestone definition. **Baseline:** `ee29562` (2026-10-25).
This is an audit plan, not an implementation specification or an acceptance claim.

## 1. Exact roadmap requirements

There are **no M5.3 requirements in the checked-in `ROADMAP.md`**. Its M5
section (lines 60–65) lists accepted M5.1 and M5.2, followed only by the
phrase “later scope”; the next heading is M6 (line 67). The roadmap supplies no
M5.3 task, deliverable, dependency, or exit criterion. `docs/DECISIONS.md`
ends the M5 decisions at ADR-038 for M5.2. Deferred ideas in other documents
are not milestone assignments. Therefore a requirements-to-tests matrix for
M5.3 cannot be completed honestly yet.

| Source | Explicit M5.3 requirement | Testable acceptance criterion |
|---|---|---|
| `ROADMAP.md:60–67` | None | None |
| M5 acceptance reports and ADR-037/038 | None | They establish the M5.1–M5.2 baseline only. |

## 2. Existing functionality available for reuse

- Rust/Axum workflow, graph, metrics, timeline, trace, explanation, safe worker,
  evaluation, and health APIs; PostgreSQL remains authoritative.
- Additive migrations 0008/0009, serial DAG readiness, lease/fencing, attempt
  history, cancellation, retry budgets, and authenticated worker protocol.
- Python durable client, trusted pure-handler registry, local M2 recording and
  strict replay, and bounded local regression artifacts.
- React/TypeScript console with bounded queries, workflow authoring and
  inspection, workers, evaluations, replay comparison, and system status.
- Existing PostgreSQL/process and browser acceptance infrastructure, Rust and
  Python regression suites, and frontend typecheck/lint/Vitest/build gates.

These are baselines, not evidence that any unspecified M5.3 feature is done.

## 3. Missing functionality and scope decision

The missing item is the **M5.3 definition itself**. Product behavior, API
contracts, persistence changes, Python SDK work, UI work, and acceptance cases
cannot be selected from the current roadmap. A separately noted frontend CI
gap, deferred React Flow idea, hosted authentication, broader M2 baselines,
and unavailable metrics must not be promoted into M5.3 by assumption.

Required input: a user-approved M5.3 roadmap entry or explicit authorization
to draft a roadmap amendment for review. Until then, no product code,
migration, protocol, or milestone-status change is authorized by this plan.

## 4. Architectural decisions that remain binding

Keep PostgreSQL as durable truth and Rust as owner of workflow transitions;
preserve independent authenticated workers, registration generations,
lease/fencing, attempt-based retries, cancellation, idempotent result commits,
and explicit external-effect ambiguity. Keep M2 strict replay separate from
distributed diagnostics. The developer console remains loopback/local-user
only, and trusted Python code is not an OS sandbox. Any future M5.3 design must
state how it preserves these contracts before implementation.

## 5. Subagent responsibilities

Three read-only subagents actually ran in this audit: `m53_roadmap_audit`
checked the binding source and ADRs; `m53_backend_audit` inventoried
Rust/PostgreSQL/Python reuse and constraints; `m53_frontend_security_audit`
checked frontend, security, tests, and CI. All independently found no M5.3
definition. No implementation subagent was assigned an invented feature.

After scope approval, assign non-overlapping ownership as requested: A owns
Rust/PostgreSQL; B owns specified Python work (or independent testing if none);
C owns relevant `web/` modules; D reviews architecture and correctness; E
owns isolated security and real-process acceptance tests. The primary agent
owns shared contracts, migrations/lockfile coordination, docs, integration,
and acceptance status. File ownership and worktree choices depend on the
actual requirements.

## 6. Implementation phases

0. **Blocked:** define and approve an exact M5.3 roadmap entry and exit gate.
1. Inventory requirement-specific dependencies; make a concrete
   requirements-to-tests matrix and non-overlapping file assignments.
2. Implement the smallest complete vertical slices with focused normal,
   invalid, failure, and compatibility tests.
3. Run disposable PostgreSQL/pgvector, real-process, browser (if applicable),
   and full Rust/Python/frontend regression gates.
4. Publish `docs/M5_3_ACCEPTANCE.md`; update status only from observed passes.

Phases 1–4 are conditional and intentionally contain no invented feature tasks.

## 7. Test strategy

No M5.3-specific test can be named without a requirement. Once defined, map
every requirement to unit, integration, negative, and end-to-end evidence.
Preserve the existing full commands in the user request and
`docs/TESTING_STRATEGY.md`; run database-gated tests on a disposable
`agentrix_test` PostgreSQL/pgvector database, process tests with real workers,
and browser tests against real persisted evidence where the feature requires
them. Record exact pass/fail/ignored/skip counts. Do not count M5.1/M5.2
acceptance as proof of new M5.3 behavior.

## 8. Security considerations

Review new endpoints, browser inputs, files, telemetry, and database queries
only after the new boundary is specified. Retain loopback defaults, bounded
requests, no browser worker token, no arbitrary Python/shell execution, and
no fabricated metrics. `uv audit --locked` previously reported four Chroma
advisory IDs; release-security approval remains a separate blocked gate until
verified remediation or human risk decision. No risk acceptance is granted.

## 9. Acceptance gates

| Gate | Current state | Requirement for change |
|---|---|---|
| M5.3 local technical acceptance | **Not evaluable** | Defined roadmap scope, completed requirement matrix, real acceptance and full regression evidence. |
| Release-security approval | **Blocked for affected Chroma configurations** | Separate verified remediation or authorized decision. |
| Hosted CI verification | **Unverified** | Actual successful hosted runs for the eventual change. |
| Production readiness | **Not assessed** | Separate operational and security decision. |

Do not mark M5.3 complete or start M5.4 while phase 0 is unresolved.
