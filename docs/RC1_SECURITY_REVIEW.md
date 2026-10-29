# RC1 focused application security review

Date: 2026-10-28. Baseline revision:
`25d1b031e45238ebd5297d0273ac4ac907765809` (`main`). This review concerns the
existing dirty working tree and the RC1 browser-boundary corrections, rather
than that committed revision alone. No commit, push, paid provider call, model
download, cloud deployment, or change to M7 policy semantics was made.

## Scope and trust model

The review inspected coordinator routing/configuration, worker and operator
credentials, protected request execution, Studio Host/Origin checks, Vite proxy
credential forwarding, artifact paths/redaction, recording/replay preflight,
provider metadata, trusted handler registration, and public security claims.
Relevant sources include `AGENTS.md`, README, roadmap, architecture, decisions,
M1 implementation plan, API/execution contracts, `SECURITY.md`,
`STUDIO_SECURITY.md`, and existing release acceptance/security reports.

Assets are operator/worker/provider credentials, workflow state, protected
operation permissions, local artifacts, and external-effect evidence. Boundaries
are untrusted browser requests into loopback HTTP services; worker requests into
PostgreSQL-backed lease/fence authority; installed trusted handlers into external
services; and untrusted local JSON/YAML into readers. A loopback bind alone does
not exclude hostile browser origins. Installed Python/Rust handlers, the local
account, database administrators, and artifact-directory writers remain trusted.

## Ranked findings and disposition

| Finding | Severity and reachability | Remediation / verification | Residual risk and release impact |
| --- | --- | --- | --- |
| Coordinator accepted an attacker-controlled Host | High browser boundary defect. The implementation owner reproduced HTTP 200 from `/version` using `Host: untrusted-rebinding.invalid` before the fix. A hostile origin resolving to loopback could reach the unauthenticated inspection/workflow API through DNS rebinding, subject to browser/network conditions. | Added a global authority guard before handlers, including unknown routes: reject remote, malformed and duplicate Host values and nonlocal absolute-URI authorities. Preserve numeric loopback, `localhost`, Vite proxy ports, and existing no-Host in-process/HTTP/1.0 requests. The initial three regressions were run red, then passed after correction; final combined evidence is below. | Does not authenticate local clients. Local processes, compromised browser extensions and deliberate remote proxies remain outside the supported boundary. Fixed for supported local browser use. |
| Body-free cancellation accepted cross-site POST | Medium integrity/availability defect requiring a known workflow UUID. `cancel_workflow` accepts a POST without JSON or credentials. A hostile page can send a simple cross-origin POST to the numeric loopback address; CORS response restrictions do not stop the mutation, and a valid local Host alone does not stop it. | Added a present-Origin guard on unsafe methods: require exactly one valid local HTTP(S) origin. Reject remote/opaque (`null`), duplicate, userinfo-bearing, and path-bearing origins before routing. Preserve no-Origin trusted CLI requests and ordinary local browser proxy requests. Regression tests include the body-free cancel route and existing method behavior. | Workflow UUID knowledge is a prerequisite, not an authorization contract. This guard does not add hosted identity or change cancellation/approval authority for trusted local callers. Fixed in implementation and regression tests; real HTTP confirmation is tracked separately. |
| Unresolved RSA lockfile advisory | Known dependency gate; no active supported binary path demonstrated. | See `RC1_RSA_DISPOSITION.md` and `RELEASE_SECURITY_FINDINGS.md` for the dedicated advisory investigation and exact fresh audit results. This application review does not mark the full lockfile audit clean. | Retain the explicit release gate and reassess feature/dependency changes. |
| Private reporting contact and artifact retention/privacy policy absent | Public-release owner decisions; local artifacts and ordinary workflow JSON can contain sensitive content. | An owner must supply a real private reporting channel and approve retention/privacy scope. No contact, policy or authorization was invented. | Remains a public-release gate. |

No additional demonstrated credential bypass, arbitrary scenario-code execution,
filesystem traversal, replay live fallback, or provider-key disclosure was found
in the inspected paths. This is a focused review, not a penetration-test or
production-security certification.

## Controls inspected

- Worker authentication requires one bounded Bearer header and constant-time
  digest comparison. Worker registration generation, exact attempt ownership,
  and fencing remain separate execution checks. A shared worker token is not
  per-worker identity; its holders are trusted for allowlisted capabilities.
- Operator authentication uses a separate versioned credential and
  domain-separated verifier. Actor identity is derived from persisted authority;
  approval decisions and protected starts remain bound to PostgreSQL state.
  The RC1 HTTP guard does not alter policy evaluation, expiry, authorization
  receipts, external-operation reconciliation, or fencing.
- Coordinator configuration rejects non-loopback binds. Workers disable ambient
  HTTP proxies and reject remote plaintext coordinator origins. The Python
  worker accepts registered pure handlers only; handler IDs are data, not
  scenario-supplied executable code.
- Studio already uses TrustedHost middleware, strict mutation Origin checks,
  bounded bodies/concurrency/deadlines, safe errors, and security/no-store
  headers. Live provider calls require explicit server opt-in. Metadata reveals
  configuration presence and registered models, not credential values.
- The dedicated browser operator client keeps bearer credentials out of browser
  storage and ordinary API calls. The Vite proxy forwards supplied authorization
  only on explicit operator/policy routes and never injects credentials.
- Artifact readers validate canonical UUIDs, schema/size bounds, duplicate-key
  rules where required, and observed symlink components. Recording readers
  reapply field-name redaction. Writers atomically replace files beneath the
  configured trusted root. Concurrent filesystem replacement is a documented
  race limitation, not a hostile-writer isolation boundary.
- Strict replay rejects missing/redacted/incomplete exact evidence before agent
  execution and never invokes live managed handlers as fallback. Trusted agent
  code can still call networks directly outside managed APIs.
- Public README, architecture, API/execution and security documentation explicitly
  limit the system to local single-operator trust, trusted unsandboxed handlers,
  field-name redaction, unsigned artifacts, and provider-specific idempotency or
  reconciliation. They do not promise tenant isolation or universal exactly-once
  external effects. Approval is distinguished from dispatch and effect success.

## Independent practical verification

The focused Python run passed **168 tests**, zero failed/skipped, in **23.03 s**:

```powershell
.venv/Scripts/python.exe -m pytest -q -rs `
  --basetemp target/rc1-security-suite-approved-tmp `
  tests/test_studio_api.py tests/test_studio_provider_reachability.py `
  tests/test_studio_multi_provider_acceptance.py tests/test_recording.py `
  tests/test_replay.py tests/test_regression_artifacts.py tests/test_worker_config.py
```

Evidence: `target/rc1-security-python-approved.log`. Coverage includes disallowed
and missing Studio Origin; loopback bind validation; oversize bodies/artifacts;
safe exception/validation errors; provider opt-in, credential-value exclusion and
bounded requests; invalid recording IDs/duplicate JSON; re-redaction; observed
symlink rejection; missing/redacted/incomplete replay evidence; and proof that
replay never invokes the live managed handler.

An additional in-process Studio probe passed **7 checks**: three remote/suffix
Host rejections; missing, remote and duplicate mutation Origin rejection; and
healthy loopback response with frame-denial/no-store headers. It used an empty
provider registry and made no model/network calls. Evidence:
`target/rc1-security-studio-negative.log`.

The focused frontend security run passed **11 tests in 4 files**, in **91.72 s**:

```powershell
# From web/
npm test -- --run src/security/api-boundary.test.ts `
  src/security/browser-boundary.test.tsx src/security/operator-proxy.test.ts `
  src/lib/operator-api.test.ts --maxWorkers=1
```

Evidence: `target/rc1-security-web.log`. These verify ordinary API credential
omission, dedicated operator requests, credential forwarding allowlists, safe
text rendering, and absence of browser credential persistence. The implementation
owner runs the combined Rust gates and live HTTP/M7 stack serially; their exact
results belong in `RC1_RELEASE_ACCEPTANCE.md`.

The implementation owner reported **5/5 combined coordinator boundary tests
passed in 34.52 s**, after both guards were implemented:

```powershell
cargo test --locked -p agentrix-coordinator --test local_host_boundary
```

Independent source review verified global middleware placement, conservative
authority parsing, static no-store errors without rejected-value reflection,
and no changes to M7 authentication/policy/transaction/fencing code. The tests
cover all-route Host rejection, local and absent Host compatibility, duplicate
Host/remote absolute URI, hostile/opaque/duplicate mutation Origin, body-free
cancel protection, and local/no-Origin method behavior. The first three Host
tests were run before implementation: two failed and local compatibility passed;
the earlier invalid-port
regression exposed a parsing detail that was corrected before their passing
run. Query/fragment/port Origin negatives are included in the owner's final
workspace rerun. Real HTTP rejection, unchanged persisted workflow state after
rejected cancellation, and M7/browser acceptance remain pending at this review's
handoff; see [full-stack acceptance](RC1_FULLSTACK_ACCEPTANCE.md) and
[consolidated RC1 acceptance](RC1_RELEASE_ACCEPTANCE.md) for their final outcomes.

### Failed attempts and environment limits

The first uv invocation failed to write its default sandbox cache. A
workspace-cache attempt reached pytest but failed fixture setup because the
default sandbox temporary directory was inaccessible: **40 passed, 128 setup
errors**, preserved in `target/rc1-security-python.log`. Adding `--basetemp`
resolved that setup failure, but the default Windows asyncio loop then stalled
inside the sandbox; that owned run was interrupted and its progress preserved
in `target/rc1-security-python-localtmp.log`. The final 168-test run used the
existing environment outside the sandbox with workspace temporary files and
passed. A separate sandbox-compatible Studio test run passed 40/40. None of the
failed/interrupted attempts is counted as a passing full run.

## Review verdict

Parent final verification: the complete hardened workspace passed 228 tests;
all sixteen normally ignored process cases passed in explicit runs. Final
optimized binaries also passed real M7/ten-view browser acceptance, including
Host 400 and Origin 403 without state changes. The strict fragment check was
added after the reviewed draft when the expanded negative test exposed URI
normalization; the complete workspace rerun passed. See the consolidated report
for literal skip counts, build profile and release binary hashes.

**Approve the two browser-boundary corrections on source and regression-test
evidence.** Both guards are narrow and appropriate for the supported local trust
model. No additional demonstrated blocker was found in the inspected application
paths. Overall RC1 acceptance still requires the separate live HTTP/M7 and full
regression results. Preserve the RSA, owner-policy, licensing and
generation-evidence gates in the consolidated RC1 recommendation; this review
does not authorize a stable-v1 or public production release.
