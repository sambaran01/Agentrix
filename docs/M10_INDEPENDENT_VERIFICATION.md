# M10 Campaign A — independent verification

Date: 2026-10-28. Reviewed working tree at baseline `25d1b031e45238ebd5297d0273ac4ac907765809`; the tree was already dirty. This report is limited to an independent review of M10 harnesses/tests and the existing RC1 Host/Origin guard. It does not certify the full campaign.

## Scope and method

Read the M10 task specification, repository instructions, project architecture and milestone contracts, RC1 security/release reports, and the new M10 Rust, Python, Studio, and HTTP-boundary tests and runners. Inspected `local_host.rs` and its boundary tests. No product code, shared M10 harness, or parent acceptance report was changed by this verifier. This report is the only authored file in this workstream.

The worktree contains pre-existing M9/RC1/M10 changes and untracked artifacts; no clean-tree diff is implied. No commit, push, hosted CI, external probe, paid model call, or service/container restart was performed by this verifier.

## Findings

### Confirmed harness false pass: Studio storage canary ordering

In the initial reviewed version of `scripts/run_m10_studio_security.cjs`, the browser storage assertion checked that `M10_SYNTHETIC_SECRET` was absent before the script's only injection of that canary: the later mocked 503 response. The assertion therefore passed without testing whether the browser persisted that canary. This is a harness coverage defect, not evidence of product data leakage. The parent moved the assertion after the canary is delivered and the generic error is displayed. The first probe must not be counted as storage-canary evidence; the corrected probe requires its own successful browser run.

### Strict replay network-denial scope

The initial `tests/test_m10_replay_security.py` patched `socket.create_connection`, `HTTPConnection.connect`, and `urllib.request.urlopen`, then replayed an agent that only calls `context.tools`. Its `denied_connections == []` assertion showed that those monitored helpers were not used by that deterministic agent. It did not prove that all Python network paths were denied or that a trusted plugin could not call raw `socket.socket.connect`/another transport. The replay workstream added raw `socket.socket.connect`/`connect_ex` guards and a denied external-IP sentinel after loop initialization. That is materially better evidence for Python socket entry points, while remaining distinct from an OS firewall or sandbox that blocks subprocess, `ctypes`, or non-Python networking. This is consistent with the documented trust boundary: strict replay prevents live managed-handler fallback, while installed Python agent code is trusted and can make unmanaged network calls.

The replay agent reports its broader recording/replay profile passed 74 tests with one symlink test skipped because the Windows environment rejected symlink creation. This verifier's initial two sandboxed focused pytest attempts (default asyncio policy and Windows Selector policy) stalled and were interrupted. Rerun outside the Windows sandbox succeeded independently: `9 passed, 1 skipped in 1.28s`; skip reason was `filesystem symlinks unavailable: OSError` at `tests/test_m10_replay_security.py:342`. Do not turn Python monkeypatch/sentinel evidence into an OS-level egress-isolation claim. The final campaign report should state the exact denial mechanism and its scope.

## Verification matrix

| Scenario | Independent status | Evidence and boundary |
|---|---|---|
| RC1 rejects hostile/duplicate Host and remote absolute-form authority before routing | **INSPECTED; prior evidence reported** | Source places `require_local_authority` outside routing; `local_host_boundary.rs` covers hostile, duplicate, malformed, and local compatibility cases. The existing RC1 reports record prior red/green and live HTTP evidence. This verifier did not rerun Cargo or the live service. |
| RC1 rejects hostile, opaque, malformed, or duplicate Origin on unsafe browser methods | **INSPECTED; prior evidence reported** | Source checks unsafe methods before handlers; tests include body-free cancellation, hostile/duplicate Origin, and local/no-Origin compatibility. The guard is a browser boundary, not authentication for trusted local processes. No M7 policy or approval implementation was changed by this guard. |
| M10 malformed/duplicate JSON, invalid UTF-8, body limit, auth rejection, path-shaped input, and unsupported methods | **SOURCE REVIEWED; execution belongs to campaign run** | `m10_api_security.rs` has direct router cases. These are Tower/in-process tests and do not establish wire-level framing, request smuggling resistance, or filesystem sandboxing. Its actor-spoof case expects rejection of an unknown `actor` field; it does not exercise a second valid operator identity. |
| M10 concurrent claims, completion/cancel races, stale fencing, DB constraints and rollback | **SOURCE REVIEWED; execution belongs to campaign run** | `m10_state_machine.rs` uses isolated `agentrix_test[_suffix]` schemas, deterministic seeds, DB-clock expiry, and cleanup-on-drop. The 32 seeds select among a small fixed set of operation patterns; this is reproducible race coverage, not broad randomized state-machine exploration or process-crash testing. |
| Pending approval survives coordinator restart, then cancellation leaves no attempt/effect | **SOURCE REVIEWED; execution belongs to chaos run** | `run_m10_chaos.py` scopes the DB name and UUID-derived schema, provisions a disposable operator credential, records persisted counts/history, and owns only its started coordinator processes. This covers one pending-approval restart scenario; it does not cover active workers, Redis outage, concurrent approval/cancel, or external effects. |
| HTTP parser/framing probes | **SOURCE REVIEWED; execution belongs to HTTP probe run** | `run_m10_http_boundary.py` limits itself to plain loopback HTTP and sends six bounded probes, including duplicate Content-Length. It checks status, response-size ceiling and reflection. A finite set of probes is not exhaustive request-smuggling verification; no proxy/intermediary is tested. |
| Strict offline replay and malformed/redacted artifact behavior | **PASS (focused independent pytest); OS-level isolation not tested** | `.venv/Scripts/python.exe -m pytest -q -rs tests/test_m10_replay_security.py --basetemp=target/m10-independent-replay-approved-tmp-2` → 9 passed, 1 skipped in 1.28s. Updated test denies a sentinel external IP through patched Python socket APIs and observes zero intercepted connections across two replays; it asserts no registered tool handler invocation. One real symlink case was skipped because symlink creation raised `OSError`. This is not OS-level network isolation. |
| Studio XSS, stale response, error rendering and storage | **CORRECTED SOURCE REVIEWED; browser rerun pending at report time** | The harness uses an isolated browser context and real React route, but supplies synthetic API data through Playwright routing. XSS/stale/error checks require a successful browser run. The storage assertion now occurs after delivery of the mocked error canary; the initial check was vacuous. |

## Existing RC1 guard review

The guard parses the Host and absolute URI authority as a strict authority, rejects userinfo, malformed ports, duplicate Host, and non-loopback hosts, and accepts loopback IPs and `localhost`. For `POST`, `PUT`, `PATCH`, and `DELETE`, a supplied Origin must be exactly one local HTTP(S) origin with no path, query, fragment, userinfo, or invalid port. Missing Host/Origin remain accepted for in-process/non-browser local callers by design. Errors are bounded and do not reflect the rejected value.

These checks mitigate browser DNS-rebinding/CSRF paths under the documented single-local-operator model. They do not authenticate a local process, protect against a compromised local account/browser extension, or make coordinator routes multi-tenant. The inspected code and tests preserve that distinction.

## Independent execution record

The focused replay pytest completed independently with 9 passes and one explicit environment skip. No Cargo result completed independently in this review. The replay agent reported 74 passes and one environment skip for the broader recording/replay profile; the parent reported that the first new Rust API test exposed missing claim setup, then was corrected, and that all six new Rust tests passed. Those broader Rust results are collaborator-run, not independent evidence here. The corrected Studio probe still needs its successful browser rerun. The full Campaign A report remains the source for campaign execution, cleanup, exact artifact hashes, and final status classifications.

## Disposition

No product vulnerability was confirmed by this independent slice. One definite harness false pass was identified in the initial Studio storage check and handed to the parent for correction. Replay network-isolation claims need to stay within the managed replay boundary unless the corrected test demonstrates a broader deny mechanism. Overall Campaign A completion remains **NOT DETERMINED** by this report.

## Parent post-review runtime note

After this independent review, parent run `m10-bb99f38a5b6e` passed actual M7,
Studio and six HTTP parser probes. The canary delivery/storage check was
corrected as requested. Expected injected 503 and actual favicon 404 resource
console messages are separately counted; zero *unexpected* console errors is
the claim, not zero total console messages. This is parent-run evidence, not
an additional independent browser execution. New real-loopback provider-fault
tests are parent-authored and were not independently rerun by this reviewer.

## Final independent review — 2026-10-28

This addendum reviews the corrected `scripts/run_m10_studio_security.cjs`,
`tests/test_m10_provider_chaos.py`, `scripts/run_m10_chaos.py`, the requested
raw full-stack and restart-chaos reports, and the new trace-viewer security
test. It does not certify Campaign A or the full Python/Rust/frontend suites.

### Source and artifact review

- The Studio harness checks the `data:,` favicon, delivers the synthetic 503
  canary before checking browser storage, asserts that the canary is neither
  rendered nor persisted, and fails on uncaught page errors or unexpected
  console errors. It distinguishes the injected 503 resource error from
  unexpected console errors. The raw full-stack report records exit code 0,
  two delivered error canaries, zero page errors, zero unexpected console
  errors, and one expected 503 console error. This evidence is from the
  recorded campaign browser run; I did not independently rerun the browser.
- The five provider cases use an ephemeral `127.0.0.1` fake Ollama endpoint,
  `trust_env=False`, `max_retries=0`, and a synthetic model name. Each waits
  until the fake receives a request, checks the expected throttle, malformed
  response, partial response, timeout, or cancellation error, and asserts one
  request only. `finally` closes the client/server and cancels and joins
  remaining server tasks. I found no success-shaped provider fallback in this
  test.
- `run_m10_chaos.py` validates a loopback PostgreSQL URL and an
  `agentrix_test`/`agentrix_test_*` database before creating a UUID-named
  schema. It starts only its own coordinator processes, strips common
  Agentrix/cloud-provider environment prefixes from the child environment,
  redacts the scoped DSN and generated credentials from coordinator logs, and
  drops only its generated schema. The raw
  `target/m10-chaos/restart-pending-approval-run2.json` records pending
  approval recovery, cancellation, approve/cancel race, duplicate-decision
  idempotent response, zero external operations, and `owned_schema_dropped`.
  The recorded coordinator exit code 1 is consistent with the harness
  explicitly terminating each process; the report's state assertions, not a
  clean process exit, establish the scenario result. The scenario covers this
  one pending-approval recovery path, not general crash/retry correctness.
- The trace-viewer test supplies HTML-shaped untrusted values across trace
  fields and checks they render as text, create no image element, and do not
  execute the injected handler; it also checks the bounded retry error state.
  This is component-level evidence, not a full-browser XSS assessment.

### Independent commands and results

- `\.venv\Scripts\python.exe -m pytest -q tests/test_m10_provider_chaos.py --basetemp=target/m10-final-review-tmp`
  — **PASS**, 5 passed in 8.45s. Executed with Windows loopback access outside
  the sandbox so the Proactor/loopback tests could complete.
- From `web/`: `npm run test -- --run src/features/traces/trace-viewer.security.test.tsx`
  — **PASS**, 1 test passed in 5.27s.
- Studio browser runner — **NOT independently rerun**; the raw campaign report
  above supplies the run evidence, and its corrected source was reviewed.
- Full Python/Rust suites, full frontend suite/build, PostgreSQL restart, and
  additional service/browser runs — **NOT RUN** in this review.

### Disposition

No new defect or weakened assertion was found in this focused final review.
The prior Studio storage-canary false pass is corrected in source and has a
successful recorded browser run. Provider failure coverage and trace-viewer
component checks passed independently. These results do not establish broad
network isolation, all-provider secret isolation, exhaustive browser security,
or Campaign A completion; broader claims remain subject to the parent report
and its full-regression evidence.
