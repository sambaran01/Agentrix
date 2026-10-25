# M5.1 Developer Control Plane — Implementation Plan

## Scope and roadmap fit

Build a local developer console for durable Agentrix execution. The roadmap's
M5 scope is a React/TypeScript/Vite dashboard over M4 observability APIs, so
this M5.1 scope is consistent. DAG editing, replay diff, cost estimates, and
hosted multi-user authentication remain outside this first control-plane
slice.

## Architecture and security decisions

- Use a standalone `web/` React + TypeScript + Vite app with React Router,
  TanStack Query, and Vitest. Keep styling custom and restrained; add no
  component library or chart package unless implementation evidence requires
  one.
- Use Vite's local `/api` development proxy to the existing loopback Rust
  coordinator. The proxy adds no credentials. Browser bundles never contain
  worker credentials. Do not add another authoritative store or backend.
- Existing workflow/diagnostic inspection is loopback-only and unauthenticated.
  Existing worker inspection shares worker bearer auth. Add distinct read-only
  console worker projections that omit arbitrary worker metadata and expose no
  worker controls; preserve authenticated worker protocol endpoints.
- Add only bounded coordinator APIs required for workflow search and overview
  aggregation. Use stable keyset pagination, allowlisted filters, and indexed
  database predicates. Do not fetch all workflow records in the browser.
- RAG values are shown only when present in persisted, safe evidence. Existing
  diagnostic spans can support retrieval/evaluation/fault summaries; numeric
  ranking metrics are explicitly unavailable unless persisted evidence
  supports them. Never fetch or render raw prompt, document, or tool payloads
  by default.
- The coordinator remains loopback-only. No public bind, worker token in
  JavaScript, localStorage credentials, SQL console, or worker administration.

## API inventory

| Capability | Current API | M5.1 use/change |
|---|---|---|
| Coordinator health/version | `GET /health/live`, `GET /health/ready`, `GET /version` | Reuse for connectivity and runtime metadata. |
| Workflow detail | `GET /v1/workflows/{id}` | Reuse. |
| Workflow steps/results/events | `GET /v1/workflows/{id}/steps`, `/results`, `/events` | Reuse steps/events; do not fetch raw results by default. Events use sequence pagination. |
| Attempts/effects | `GET /v1/workflows/{id}/steps/{step_id}/attempts`, `/external-operation` | Reuse for attempt and ambiguity inspection. |
| Timeline/trace/metrics/explanation | `GET /v1/workflows/{id}/timeline`, `/trace`, `/metrics`, `/explain` | Reuse bounded persisted evidence and completeness markers. |
| Worker inspection | `GET /v1/workers`, `GET /v1/workers/{id}`, `/events` | Existing endpoints require worker bearer auth; keep them unchanged for workers. Add separate safe console projections with no arbitrary metadata. |
| Workflow explorer | No list endpoint | Add cursor-paginated `GET /v1/workflows` with bounded status/time filters and stable ordering. |
| Overview aggregates | No aggregate endpoint | Add a bounded-time-window summary query for status counts/recent failures; never derive totals by browser-wide enumeration. |
| RAG evaluations | No durable cross-run evaluation API found | Reuse workflow trace/metrics and safe persisted evaluation diagnostics. Expose metric values only if stored evidence contains them; otherwise label them unavailable. |

## Ordered tasks and ownership

1. **Backend contract and queries (Subagent A):** workflow keyset listing,
   bounded overview aggregation, safe read-only worker projections, query
   bounds/indexes, and Rust integration tests. No execution-state mutations.
2. **Frontend foundation (Subagent B):** `web/` package, routes, API types and
   client, shared layout/components, loading/error/empty states, and unit-test
   configuration.
3. **Workflow observability (Subagent C):** workflow explorer/detail, timeline,
   attempts, trace hierarchy, and evidence-based explanation UI.
4. **Workers and evaluations (Subagent D):** worker registry/health and
   persisted RAG evaluation/fault evidence views; unavailable fields stay
   explicit.
5. **Security/accessibility/acceptance (Subagent E):** isolated browser and
   API acceptance/security tests, keyboard/accessibility coverage, and
   packaging/startup verification.
6. **Primary integration:** review API contract and all work, resolve type and
   UX seams, update repository documentation and roadmap status only after
   acceptance gates pass.

## Checkpoints

- **Backend contract:** API tests cover filtering, pagination, bounds, stable
  ordering, missing IDs, and worker projection data minimization.
- **Connected UI:** workflow list/detail and workers display real coordinator
  data with correct loading, error, empty, and disconnected states.
- **Acceptance:** frontend typecheck/lint/unit/build, real PostgreSQL browser
  acceptance, Rust/Python regressions, security review, and dependency audit
  results are recorded without conflating local, release-security, hosted-CI,
  or production-readiness verdicts.

## Risks and limits

| Risk | Mitigation |
|---|---|
| The coordinator is a loopback-only, single-developer service without tenant auth. | Keep the console local-only and read-only; never label it hosted or multi-user. |
| Workflow outputs and worker metadata may contain secrets. | Avoid raw results and arbitrary worker metadata; use explicit safe projections and text rendering. |
| Diagnostic traces may be incomplete or retained only temporarily. | Preserve backend completeness/status fields and label missing evidence instead of reconstructing spans. |
| RAG ranking values may not be persisted in distributed diagnostics. | Display only persisted metrics; report unsupported fields as unavailable. |
| Chroma remains vulnerable in affected extras. | Preserve the four-advisory release blocker in UI/docs and `uv audit` results. |
