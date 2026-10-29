# M10 Campaign A — Studio Security Evidence

This document records the Studio-focused portion of Campaign A. It does not
represent acceptance of the coordinator, workers, database, Redis, replay, or the
full Campaign A. The Python Studio API is an unauthenticated local development
service; its supported boundary is loopback binding, an explicit local browser
Origin allowlist, operation limits, and server-side action gates. It is not a
multi-user authorization boundary or a sandbox for installed Python agents.

## Scope and trust boundaries

| Boundary | Assets and untrusted input | Enforced boundary |
| --- | --- | --- |
| Browser to Vite proxy to Python Studio API | Scenario and fault selections, provider actions, evaluation and comparison payloads | Loopback-only targets; exact Origin check for mutations; typed request contracts; 1 MiB request limit; strict registered IDs; live calls disabled by default |
| Server configuration to provider registry | Provider credentials, model IDs, endpoints, AWS credential chain | Values are server-owned; metadata exposes configured booleans and bounded identifiers, not credential values; provider requests require explicit server opt-in |
| Scenario directory to Studio catalog | YAML, symlinks, malformed and oversized files | Scanned and validated at server startup; browser sends catalog IDs only; Python agents remain trusted in-process code |
| Studio artifacts to API and browser | Run summaries and versioned evaluation/comparison artifacts | Canonical IDs, schema validation, bounded artifact size, safe summary response models |
| Coordinator evidence to React views | Trace fields, workflow names, statuses, and error categories | React text rendering; bounded API pages; trace graph construction cuts malformed parent cycles |

The browser is not an authorization boundary. Direct requests to the Python API
must still fail when Origin is missing or disallowed, and a direct provider-test
request must fail unless the server owner enabled live calls. This local API has
no user authentication. Durable approval authorization belongs to the Rust
coordinator and is assessed in the separate Campaign A workstream.

## Test matrix

Status meanings follow the Campaign A acceptance contract: PASS is directly
verified; FAIL is a reproducible defect; BLOCKED is an environmental limitation;
NOT TESTED means no execution evidence; NOT APPLICABLE is outside the documented
trust model.

| Scenario | Status | Evidence |
| --- | --- | --- |
| Studio UI does not interpret scenario and trace values as HTML | PASS | Focused Vitest run: `34 passed`; the new `trace-viewer.security.test.tsx` injects an `<img onerror>` payload, verifies it remains text, and confirms no image node or script execution. |
| Stale scenario-detail response cannot replace a newer selection | PASS (actual browser, injected responses) | Browser harness delays the first synthetic response and selects a second scenario before it resolves. |
| Studio API errors do not reflect server-supplied private messages | PASS (actual browser, injected response) | Browser harness injects a synthetic error envelope containing a canary and checks visible text. |
| Browser storage does not retain a synthetic secret canary | PASS (actual browser, delivered synthetic canary) | Browser harness inspects localStorage/sessionStorage after Studio navigation. |
| Cross-site and absent Origin requests cannot mutate Studio | PASS (unit/API) | `python -m pytest --basetemp <writable-temp> tests/test_studio_api.py -q`: 42 passed. Includes existing missing/disallowed-Origin coverage and a new cross-origin provider test asserting the mock handler was never called. |
| Duplicate Origin request cannot mutate Studio | PASS (combined Origin value) | The direct browser-service probe sends a combined duplicate Origin value and returned HTTP 403; this is a combined value rather than two separate wire headers. |
| Direct one-token provider call cannot bypass disabled server live-call setting | PASS (unit/API) | Same 42-test focused Python run; direct endpoint test asserts HTTP 409 `LIVE_CALLS_DISABLED` and zero mock-provider calls. |
| Provider metadata serializes no credentials | PASS (unit/API) | Same focused Python run includes existing secret-presence metadata coverage. |
| Trace load errors are recoverable and do not disclose response details | PASS (component) | Focused Vitest run: retry state displays a generic message and invokes retry; live browser API-failure probe remains pending. |
| Provider health/model checks, local listener binding, CSP, no-store, and no-CORS controls | PASS (unit/API) | Same 42-test focused Python run includes existing host/origin/header and provider-check boundaries; M10 script also checks headers and CORS against the supplied service. |
| Installed Python agent is sandboxed from filesystem/network | NOT APPLICABLE | Studio explicitly trusts installed Python agents and runs them in-process; loopback binding does not constrain them. |
| Production or multi-user security of unauthenticated Studio API | NOT APPLICABLE | Studio documents itself as a local development service, not a shared or production service. |

## Browser harness

[`scripts/run_m10_studio_security.cjs`](../scripts/run_m10_studio_security.cjs)
uses the installed `playwright-core` and Edge binary, launches with an isolated
browser context and Chromium sandbox, and accepts already-running loopback URLs.
It does not start services, make provider calls, use user cookies, or contact
external hosts. Browser-rendering payloads and secret markers are synthetic.

PowerShell invocation after the parent campaign has started isolated services:

```powershell
$env:AGENTRIX_PLAYWRIGHT_CORE = 'C:\Users\Lenovo\Desktop\Glassbox\frontend\node_modules\playwright-core'
$env:AGENTRIX_M10_BROWSER_PATH = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$env:AGENTRIX_M10_STUDIO_BASE_URL = 'http://127.0.0.1:5173'
$env:AGENTRIX_M10_STUDIO_API_URL = 'http://127.0.0.1:8765'
node scripts/run_m10_studio_security.cjs
```

## Results and limitations

No Studio production defect has been confirmed. The focused API and frontend
regressions passed; full browser verification against the campaign's isolated
services remains pending. The report must be updated with exact browser outcomes,
service revisions, and any reproduced/fixed defects before assigning PASS to the
browser rows.

This work does not assess arbitrary installed-agent behavior, live provider
availability, production isolation, or multi-user authorization. It never uses
real credentials or a paid provider request.

## Parent actual-browser acceptance

Final run `m10-bb99f38a5b6e` passed against the real loopback coordinator, both
workers, Studio API and Vite; raw evidence is under
`target/m10-a/fullstack/m10-bb99f38a5b6e/report.json`. Direct health/security
headers, missing/hostile/combined duplicate Origin denial, actual Simulation Lab
API connectivity, synthetic HTML/script escaping, stale-response selection,
and a delivered HTTP-503 error canary's body/storage redaction passed. Two
error-canary responses were delivered. Browser page errors: 0; unexpected
console errors: 0. One deliberately injected 503 resource error and one actual
`/favicon.ico` 404 were counted separately, not hidden as zero total errors.
The latter is a low-impact missing development icon, not an authorization defect.
The live-disabled provider action had no configured provider/model in this
scrubbed runtime, so that runtime branch is NOT APPLICABLE; seeded direct API
regressions verify the server gate without invoking a provider.

Initial browser attempts exposed acceptance-harness issues: ambiguous Scenario
label, a storage assertion made before canary delivery (found independently),
and unclassified expected resource errors. The harness was corrected and rerun;
those attempts remain failed in retained logs. No product security defect was
confirmed. Ten normal console routes loaded with 58 successful API responses,
M7 approval survived refresh/reauthentication and a local registered support
simulation passed its two assertions. Replay's empty browser view is not replay
execution evidence. The final browser evidence supersedes earlier pending
statements in this workstream report. Provider-metadata scanning is a bounded
field-pattern check; synthetic-secret tests provide separate evidence.

## Final missing-resource remediation

Parent run `m10-be9f72e0ae8a` repeated all stack and security probes after a
minimal `web/index.html` correction: explicit `rel="icon" href="data:,"` prevents
an automatic missing `/favicon.ico` request. The prior 404 was reproduced in
isolated browser runs; the final script asserts the icon declaration and accepts
no 404 console exceptions. Final result PASS, zero page/unexpected console errors,
one deliberately injected 503 console error and two delivered canaries. This
supersedes the preceding missing-favicon disposition; no branding redesign was
introduced. The root production build was repeated after the HTML-only fix.
