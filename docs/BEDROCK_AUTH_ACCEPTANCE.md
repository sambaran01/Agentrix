# Bedrock authentication — local acceptance (2026-10-29)

Status: implemented and verified offline; **live AWS authentication/inference
NOT RUN**. No credentials were requested in chat, printed, or sent to AWS.
No infrastructure, hosted CI, package/model downloads, commits or pushes.
HEAD at acceptance is `25d1b031e45238ebd5297d0273ac4ac907765809` with the
existing dirty RC1/M9/M10 work preserved. This does not close unrelated release
gates or imply universal Bedrock model/account support.

## Authentication selection

One existing provider and one shared SDK-auth helper serve generation and
Titan embeddings. The constructor `auth_mode` overrides
`AGENTRIX_BEDROCK_AUTH_MODE`; absent/empty mode retains legacy SDK selection.

| Mode | Locally verified behavior | Live limit |
|---|---|---|
| `api_key` | One SDK bearer path for both opaque short/long key labels. SDK IAM resolver is isolated per client session; unrelated IAM keys/profiles do not alter the signer. | Actual key validity, expiry, revocation and account/region permission not checked. |
| `iam` | Explicit IAM environment pair/session token, SDK SigV4 despite conflicting bearer/profile environment. Missing pair fails before credential resolution. | Temporary session validity not checked; supply its session token. |
| `aws_profile` | SDK profile chain; synthetic named-profile file verified; role delegation requires no profile/static key. Named-profile presence hints ignore conflicting partial environment IAM keys, matching the explicitly selected SDK profile. | Real role/SSO/credential-process resolution not exercised. |
| `legacy` | Existing omitted-mode client construction and injected-client tests retained. | SDK's pre-existing selection applies; choose explicit modes for deterministic new configuration. |

There is no short/long key classifier, token-format lifetime inference,
credential fabrication, handwritten signing/header injection, process-global
environment mutation or automatic authentication fallback. Unsupported mode
values fail with a static safe error; invalid/expired authorization errors
are sanitized and are not retried as another method.

The installed boto3/botocore **1.43.119** declares bearer support for BOTH
`bedrock` and `bedrock-runtime`. Service/operation metadata is checked before
sending bearer requests; an explicit operation override without bearer support
fails closed. This is SDK compatibility evidence, not proof that a particular
key has AWS permission. SDK session-component usage needs regression on upgrade.

## Coverage and evidence

- Before-send interception verifies SDK-generated Authorization schemes for
  **3 modes ×5 operations**: Converse, ConverseStream, InvokeModel (Titan
  embedding target), GetFoundationModelAvailability and GetInferenceProfile.
  Interception raises before HTTP transport; **zero AWS requests**.
- Runtime mock responses cover text/tools/structured output, usage, streaming,
  explicit InvokeModel schemas, timeout/rate limits and sanitized failures.
- Both API-key lifetime labels take the same path. Expiration tests use mocked
  AWS error codes, not real expired credentials. No expiry/refresh guarantee.
- Titan uses the same session/signature helper. Configured RAG embeddings now
  pass the mode from their config mapping, even if process mode differs.
- Existing managed recording/strict replay, comparison and SDK integrations
  pass; the recording wrapper is exercised in legacy plus all three explicit
  modes. One mock generation is recorded and replayed without a second call.
  Credential values are not part of model requests or recording identity.
- Studio exposes only an optional authentication enum and presence hints;
  configured status never means authenticated. Read-only instructions cover all
  three choices and both API-key lifetimes. No credential form or browser store.
- SDK-supported availability checks use the selected signer, retain the server's
  existing live opt-in and do not generate text. Opening the page does not call
  AWS. Runtime one-token tests still require the existing explicit confirmation.

Logs and local harnesses are under `target/bedrock-local-config/` (ignored).

| Check | Result | Evidence |
|---|---|---|
| Focused Bedrock/auth/embedding/Studio/replay | **162 passed** | `bedrock-auth-acceptance.log` |
| Full installed offline Python profile | **1,175 passed, 16 skipped, 9 live deselected** | `python-auth-release.log` |
| SDK mypy | **121 source files passed** | `mypy-auth-release.log` |
| Ruff and format | PASS | `ruff-auth-release.log`, `format-auth-release.log` |
| Rust libraries +format | **46 passed**, format PASS | `rust-unit-auth.log`, `rust-format-auth.log` |
| Frontend all tests | **252 passed, 31 files, 66.46 s** | `frontend-auth-release.log`, exit 0 |
| Frontend typecheck/lint/build | **All passed** | `frontend-*-release.log`, exits 0; no hosted CI |
| Actual local Studio/Vite/Edge | **All 3 modes passed** | `browser/report.json`; synthetic keys, SDK client creation forbidden; no health/inference button clicked |

The 16 Python skips are 15 unavailable disposable PostgreSQL/pgvector checks
and one Windows symlink privilege check. They are not passes. Live tests remain
excluded by the existing profile. Rust production source is unchanged; the
relevant library regression ran, not another database/process campaign.

Initial test runs under the restricted Windows temp-directory sandbox failed
at fixture setup; the approved local execution succeeded without changing
event-loop policy or assertions. A mistyped nonexistent harness test path was
corrected before running the actual Bedrock test files; it was not a pass.

## Review and corrections

The requesting-code-review skill dispatched a fresh Sol reviewer. Its P2
finding was that the configured embedding factory discarded the mode in the
mapping. A failing config-`api_key` versus process-`iam` test reproduced the
issue; the factory now passes the mode explicitly and the reviewer confirmed
the fix. No remaining blocking finding was reported in the scoped static
review. The reviewer did not rerun the complete suite or contact AWS.

The real browser also found a misleading availability-control condition:
Bedrock model availability is not a generic runtime endpoint probe. The UI now
uses configured model availability independently of the generic endpoint flag.
An initial blanket restriction on API-key control checks was rejected after
inspecting the SDK's advertised support; service/operation capability checks
and signed-request interception replace that assumption. Earlier failed logs
are retained, not relabeled as successful acceptance.

## Configuration and security handoff

`C:\Users\Lenovo\Desktop\Agentrix\.env` exists, is ignored/untracked, and its
existing bytes/credentials were preserved before appending the blank mode
selector and commented examples. No preferred mode/model/region was forced.
`.env.example` contains names and placeholders only. Bearer/profile alternatives
are commented so a blank bearer variable does not alter legacy SDK selection.

Explicit local loading is `uv run --env-file .env agentrix studio serve`, or
the same prefix for the Python worker that actually invokes Bedrock. uv file
variables are local to that child process and descendants; process environment
wins. The SDK never searches for `.env` automatically. No credentials are
added to coordinator/worker JSON, Rust startup or Vite configuration. Do not
use `VITE_` secret variables or enable SDK HTTP debug logging with real keys.

See [all configuration blocks](BEDROCK_CONFIGURATION.md). No actual user key
was used by acceptance; browser processes had only synthetic credentials, and
SDK client creation was forbidden in the local Studio test server. Browser
navigation used isolated Edge, never a personal profile; owned test services
are stopped in finally blocks. Coordinator sidebar health is outside that
Studio-only browser scope; no full durable-stack rerun is claimed here.

The in-memory artifact scan found no matches for the two active credential
values long enough for meaningful substring scanning. One pre-existing
`AWS_SECRET_ACCESS_KEY` field is incomplete and was left untouched; its very
short value produced incidental matches in ordinary source text and was
excluded from that scan, not treated as successful authentication. Synthetic
AWS canaries independently test Studio/error/recording redaction. See
`secret-scan.json` and the retained first-scan false-positive record. No real
credential values were printed or included in these reports.

Remaining: user chooses one mode and fills region/model and the appropriate
credential source; live AWS validity, permissions, key expiry/revocation,
real SSO/roles and regional model access await explicit authorization. API
request counts, token limits and cost must be separately approved before live
acceptance. No AWS connectivity or inference test is authorized by this report.

## Reproduction (offline)

Run from the repository root without loading real keys into the tests:

```powershell
uv run --offline --no-sync python -m pytest -q tests/test_bedrock_auth.py tests/test_bedrock_provider.py tests/test_bedrock_embeddings.py tests/test_studio_bedrock.py tests/test_bedrock_recording_replay.py tests/test_bedrock_embedding_configuration.py tests/test_m9_bedrock_smoke.py
uv run --offline --no-sync python -m pytest -q -rs
uv run --offline --no-sync mypy packages/python-sdk/src
uv run --offline --no-sync ruff check .
uv run --offline --no-sync ruff format --check .
```

Frontend: `npm test -- --run --maxWorkers=1`, `npm run typecheck`,
`npm run lint`, `npm run build` in `web/`. Rust: `cargo fmt --all -- --check`
and `cargo test --locked --workspace --lib -- --test-threads=1`, using the
existing low-memory target and one build job on this host. Browser harnesses
under the evidence directory use synthetic environment values only.
