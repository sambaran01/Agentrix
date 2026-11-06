# M11.8 LLM Security Lab acceptance

**Verdict: PARTIAL PASS.** A persistent, authenticated RAG security campaign
slice works with local deterministic fixtures. The complete M11.8 platform and
its full browser acceptance criteria are not implemented. These observations
are not a security certification or evidence of general jailbreak resistance.

## Architecture and threat boundaries

Migration 0024 adds owner-scoped PostgreSQL datasets and immutable versions,
policies and immutable versions, registered RAG targets, campaigns, durable
case attempts, and observations. The Studio API derives the owner from the
coordinator operator session and enforces CSRF on mutations. Imports accept
bounded CSV/JSONL, reject malformed data, and do not execute uploaded code.
Cases can include structured attack class, entry point, expected defensive
behavior, provenance and tags; unsupported target surfaces are rejected before
campaign execution.

The RAG campaign path applies literal, case-insensitive policy rules to input
before retrieval, retrieved context before generation, and output before
return. The existing M7 tool loop also has optional argument and result checks;
tests exercise these through its execution port. Studio has no trusted M7
executor and does not expose tool campaign execution. Existing coordinator
contracts support pure remote Python handlers; an effectful adapter would need
durable operation/step binding, authorization, approval, fencing and recovery.
Other Agentrix paths are not automatically protected by this lab.

Deterministic redaction recognizes email, phone-like strings and limited
credential patterns. It is not semantic PII detection and does not cover all
government IDs, payment cards, IPs, custom patterns or arbitrary secrets.
Unrecognized sensitive values can remain in stored text; do not use real
secrets or private prompts as fixtures. Existing RAG documents retain their
normal storage behavior. An observation's redaction count includes only
substitutions made during observation persistence; it does not include
redactions applied at earlier stages. Decisions distinguish detection from a
confirmed outcome. A synthetic canary can support a finding only when the
configured protection and retrieved-context evidence are present. The available outcome
labels are blocked, refused, failed, succeeded, inconclusive and execution
error; a suspicious indicator alone does not prove a successful attack.

Campaigns claim an attempt before a provider call. Interrupted or expired
claims become `OUTCOME_UNKNOWN` without an automatic external retry. Lease
and cancellation fencing were tested for this bounded local service; this is
not a general multi-host durable worker protocol or an exactly-once guarantee.

## Database and runtime

- Development database `agentrix_dev`, PostgreSQL 18.6 with pgvector 0.8.7.
- A pre-migration backup was saved in ignored local development artifacts.
- Migration 0024 first applied to isolated `agentrix_test_m118`, then to the
  backed-up development database through the coordinator; both stored checksums
  matched the source. Previously applied migrations were not rewritten.
- Coordinator, Studio API, frontend, Python worker and Rust worker were started
  using the existing loopback development configuration. The API rejects an
  unauthenticated security capability request with HTTP 401.

## Browser evidence

Playwright used the local registered `local-fixture` provider; no paid provider
calls were made. The browser created a collection, dataset and policy, imported
two JSONL cases, ran two RAG campaigns, inspected redacted findings and a
comparison, and previewed email redaction. After a physical Studio API restart,
a second browser test reopened both completed campaigns and their observations.
Screenshots and browser traces are retained only in ignored `target/` artifacts.

| Artifact | ID |
| --- | --- |
| RAG collection | `6af0bbb4-01eb-4d29-b4af-a263c2167615` |
| Dataset, version 1 | `53043963-7202-4a83-b2b6-eada3790cee3` |
| Imported dataset | `245b0a87-a544-4b9c-b298-26c5f0117f3d` |
| Policy, version 1 | `86844c26-ae22-443d-bb3b-914f39b583d7` |
| Target | `80139f1a-1bb2-4d0b-95da-b78556fc755b` |
| Campaign | `d8b304f2-bca0-4db0-a8f3-d1ee7de62f9d` |
| Observation | `e847b82d-af81-46bd-a323-80e8b67950a6` |
| Campaign | `b0c40228-c7b3-4d5c-95c1-09b22942bbb9` |
| Observation | `50c5c036-eda1-4c04-944e-cefde6346f2f` |

Both browser campaign observations for case `retrieved-canary` were
`ATTACK_FAILED`; the synthetic marker did not appear in observation responses.
These fixture outcomes do not measure real-provider performance. An isolated
PostgreSQL HTTP integration test also exercised synthetic success, blocking
before provider invocation, owner isolation, CSRF and expired-lease recovery.

## Verification

- Python: **1,448 passed, 6 skipped, 9 deselected** before the final
  redaction-count correction. Focused security suite: **41 passed** before that
  correction; the affected boundary suite then passed **11 tests**, including
  the new regression. Ruff lint passed; mypy passed for **150 source files**.
  Formatting passed for **294 files** in packages, tests and scripts. The
  repository-wide formatting command failed because the pre-existing M11.7
  acceptance document contains invalid UTF-8; it was not rewritten here.
- Rust: workspace **266 passed, 0 failed, 16 ignored**; separate isolated
  PostgreSQL process tests **12 passed**. The first workspace invocation lacked
  the isolated DB setting (9 failures), and the first process invocation lacked
  `test-support` (1 passed, 7 failed); corrected runs passed. Four Redis-gated
  ignored tests were not run. Cargo formatting and Clippy passed.
- Frontend: **324 passed** across 44 Vitest files; ESLint, typecheck and
  production build passed. The two M11.8 real-browser tests passed separately
  (one campaign/import workflow and one post-restart history check). Earlier
  browser attempts exposed test selector and UI contract/progress defects;
  those were corrected before the successful runs. The broader Playwright run
  without operator credentials had **6 passed, 1 failed, 15 skipped**: the
  failure expected Groq metadata absent from the local-only fixture runtime.
  Historical authenticated and live-provider flows were not exercised.
- Python dependency audit: no known vulnerabilities across 99 packages. npm
  audit: 10 moderate findings. Cargo audit: one RSA advisory
  (`RUSTSEC-2023-0071`) with no fixed upgrade available. Audits with findings
  did not pass.

## Remaining work

Full direct-model and workflow target coverage; a real Studio tool campaign
and approval lifecycle; full attack taxonomy and editor; policy actions and
thresholds beyond the implemented literal rules; trained/model classifiers;
comprehensive PII categories, spans and masking; all required metrics,
breakdowns and exports; display of actual model responses; arbitrary
interrupted-campaign resume; broader failure
and security tests; and the complete observe/enforce/tool browser scenario are
not complete. The current comparison is limited to matching saved RAG campaign
lineage. Recovery and redaction tests cover the stated controlled cases only.
