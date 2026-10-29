# M10 API and authorization audit

**Status: bounded local checks verified; remaining limits explicit.** This report covers the coordinator HTTP API and M7 operator boundary. It is scoped to local API review; it does not certify the whole M10 campaign or production security.

## Threat model and trust boundaries

The coordinator is a local-first service bound to `127.0.0.1` by default. Its documented threat model trusts the local operating-system account and trusted local programs. Loopback is not a multi-user boundary: another process running as that user can call the legacy API and can interfere with local files or processes. The M7 operator credential adds possession-based authorization for policy-bearing workflows and human decisions; it does not provide tenant isolation, MFA, or protection from a compromised local account or database administrator.

| Boundary | Enforcement observed in source | M10 interpretation |
|---|---|---|
| Network to coordinator | Safe default loopback bind; local-authority middleware checks Host and absolute-URI authority; mutating browser requests with Origin are restricted to local origins | Intended browser DNS-rebinding/CSRF defense. Missing Host and missing Origin remain accepted for HTTP/1.0, in-process, and non-browser local clients. This does not authenticate local processes. |
| Local caller to ordinary workflow APIs | Workflow reads, no-policy workflow creation, and cancellation do not require the M7 operator credential | Intentional local-user trust boundary documented by the API/M5 contract; not tenant authorization. Browser mutations still pass the Origin check. |
| Local caller to M7 protected operations | Policy-bearing workflow creation, approval read/decision routes, policy evidence, and protected external-operation resolution use operator authentication | The actor comes from the persisted credential record. Request bodies cannot choose an actor. Worker credentials are separate. |
| Worker to coordinator | Worker routes use worker bearer authentication and current registration/generation checks | A worker token cannot substitute for operator authority. Detailed worker/fencing coverage belongs to the distributed audit. |
| HTTP body to handlers | Axum JSON extractors and a 2 MiB default body cap; request structures deny unknown fields; API errors use stable bounded envelopes | JSON and query inputs are untrusted. Domain-specific limits also apply. In-process tests do not establish wire-level HTTP framing behavior. |
| Persisted approval to execution | PostgreSQL stores policy snapshot, approval lifecycle, audit events, and per-attempt authorization receipts; claim/start revalidate the binding | Approval is permission for one bound operation attempt, not a claim of exactly-once external effects. |

The authorization binding includes workflow, step, operation key, handler identity, effective step input, policy ID/version/fingerprint. Exact policy rules and defaults are validated as data; policy expressions are not evaluated as code. Trusted local Python/Rust handlers are not sandboxed by this API.

## API surface reviewed

- Ordinary coordinator workflow, worker-inspection, health, and console read routes.
- `POST /v1/workflows`, including the distinction between legacy no-policy creation and authenticated policy-bearing creation.
- `POST /v1/workflows/{id}/cancel` and protected external-operation resolution.
- M7 `GET /v1/approvals`, approval detail/history, approve/reject, and workflow-policy evidence.
- Worker-control routes and worker bearer authentication as a separate identity domain.
- Local Host/Origin middleware, JSON extraction, stable error mapping, route fallback, and body limits.

## Adversarial API test matrix

Status below distinguishes source review from executed evidence. No M10 test result is inferred from a proposed test or earlier milestone report.

| Scenario | Status | Evidence / boundary |
|---|---|---|
| Unauthenticated policy workflow creation | PASS | New DB-backed regression in `tests/m10_api_security.rs`; execute only against the isolated `agentrix_test[_suffix]` database. Earlier M7 acceptance reports negative live API cases. |
| Unauthenticated approval list/detail/decision | PASS | New DB-backed regression checks 401 and verifies the approval remains pending. Earlier M7 release evidence covers absent/invalid credentials. |
| Caller-supplied actor and duplicate Authorization headers | PASS | New DB-backed regression; source uses `deny_unknown_fields`, rejects multiple Authorization values, and derives actor from authenticated authority. |
| Malformed JSON, invalid UTF-8, duplicate modeled JSON fields | PASS | New no-database regression expects sanitized 400 responses. |
| Oversized JSON body | PASS | New regression expects the existing 2 MiB limit and sanitized 413 response. Existing `http_contract.rs` and worker HTTP tests cover prior body-limit behavior. |
| Host rebinding, duplicate Host, absolute-form remote authority | PASS (fresh full workspace) | `tests/local_host_boundary.rs` exercises these cases against the in-process router. The file is part of the active shared work and was not changed by this audit. |
| Cross-origin, malformed, duplicate Origin on mutations | PASS (fresh full workspace) | `tests/local_host_boundary.rs` covers hostile origins, duplicate Origin, and accepted local origins. This is a middleware-level test, not a browser test. |
| Unsupported methods and path-traversal-shaped URLs | PASS | New regression checks bounded method errors and absence of file-like output; it does not emulate a proxy or test server filesystem access. |
| HTTP request smuggling / conflicting framing | PASS (six bounded wire probes); exhaustive variants NOT TESTED | Parent raw-socket runner verified conflicting Content-Length and invalid header controls return 400; no intermediary/proxy smuggling assessment is claimed. |
| CORS behavior | PASS (direct Studio headers); full preflight corpus NOT TESTED | Actual Studio health had no Access-Control-Allow-Origin and hostile mutation Origins returned403. Source has no coordinator CORS layer; this is not an exhaustive browser preflight assessment. |

## Source findings and intentional limits

### Confirmed by source inspection

- Operator middleware reads the persisted authority before reaching protected handlers and adds `Cache-Control: no-store` to successful protected responses. Missing authority fails closed; missing or invalid bearer credentials map to a generic 401 response.
- Operator authentication accepts exactly one bounded `Authorization: Bearer agx_op_v1_…` value. The stored verifier is compared in constant time, and the caller does not supply actor identity.
- `CreateWorkflowRequest` and approval decision bodies reject unknown fields. This prevents an `actor` field from being accepted as authority.
- The router applies a 2 MiB `DefaultBodyLimit`; handlers map JSON rejections to stable API errors instead of returning parser details.
- Host and Origin middleware runs outside routing. The existing boundary tests cover unknown paths too, preventing a route miss from bypassing host validation.
- The HTTP router has no CORS middleware. This reduces cross-origin read access but is not itself authentication; local caller trust remains as described above.

### Intentional local trust boundary

No M7 credential is required for no-policy workflow creation, ordinary workflow reads, or cancellation. Those operations remain available to local programs under the documented single-user local model. This would be insufficient for a network-exposed or multi-tenant deployment, which is explicitly outside the current contract. Do not describe the UI as the authorization boundary.

## Reproduction commands

Executed by the parent with the campaign's isolated database and low-memory build profile:

```powershell
cargo test --locked -p agentrix-coordinator --test m10_api_security workflow_json_boundary -- --nocapture
cargo test --locked -p agentrix-coordinator --test m10_api_security traversal_like_paths -- --nocapture
$env:AGENTRIX_TEST_DATABASE_URL = "<isolated agentrix_test database URL>"
cargo test --locked -p agentrix-coordinator --test m10_api_security authenticated_operator_routes -- --nocapture
```

The parent executed all three tests: **3 passed**; the full workspace reran them successfully. Do not provide a persistent database URL or credential in the report. The DB test creates a unique schema and refuses database names outside `agentrix_test` or `agentrix_test_*`.

## Remaining verification

- Run the new tests against the isolated database and record exact results.
- Exercise the real listening coordinator over bounded loopback HTTP for method, header, and malformed framing behavior; Tower tests do not cover smuggling.
- Verify browser CORS/preflight behavior in the actual Studio/browser environment.
- Review any newly reproduced defect with the parent before editing shared production files.
- Record any finding as FAIL only after a reproducible regression demonstrates it; otherwise classify it as NOT TESTED or an intentional trust-model limit.

## Parent execution reconciliation

`target/m10-a/new-rust-tests-repeat.log`: three API tests passed (1.53s).
The initial DB case failed because the test expected an approval before invoking
the scheduler claim boundary; adding the missing claim setup fixed the test.
This was not a production defect. `target/m10-a/rust-workspace.log` passed all
234 workspace tests, including the five existing Host/Origin tests.

The actual listening coordinator was probed in run `m10-bb99f38a5b6e`:
conflicting Content-Length, invalid header control, duplicate Host and remote
absolute authority each returned 400; hostile Origin on an unknown mutation
route returned 403; valid liveness returned 200. All six responses were bounded
and did not reflect the attacker authority. This is finite parser evidence,
not exhaustive smuggling verification. Real M7 API/browser checks also passed.
Studio's no-CORS headers and hostile-origin mutation rejection were directly
verified; no cross-origin credentialed read success is claimed. The initial
NOT TESTED rows above referring to exhaustive framing/preflight retain that
narrow scope; see the campaign roll-up for exact executed coverage.
