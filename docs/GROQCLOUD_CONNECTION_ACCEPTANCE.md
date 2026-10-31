# GroqCloud connection and provider onboarding acceptance

**Status: PASS for Groq metadata verification and encrypted saved-key metadata verification; PARTIAL for the wider BYOK workflow objective.** No generation/inference request was made.

## Tested revision and environment

- Repository `HEAD`: `7ac2a9588674e21ddc80c6fdb33f9774dd6d93b5`.
- The working tree was already dirty and contained other Agentrix work before this focused task; no commit was created.
- Studio: `http://127.0.0.1:5173`; existing coordinator: `http://127.0.0.1:8080`; Python Studio API: `http://127.0.0.1:8765`.
- Isolated provider-session acceptance Studio/coordinator: `http://127.0.0.1:5174` → `http://127.0.0.1:8081`, backed by a new database in the existing task-owned pgvector container. This did not replace or modify the existing coordinator database.
- PostgreSQL was accepting connections on host port `55439`; Redis returned `PONG` on `56379`.
- Vite, Python API, both coordinators, and the existing PostgreSQL/Redis containers were left running. No existing service was stopped except the Python Studio API, which was restarted to load the source changes and configured model.
- Groq key source for the Studio registry: the existing local `.env` `GROQ_API_KEY`. Selected model: `AGENTRIX_GROQ_MODEL=openai/gpt-oss-120b`. The key was not printed or added to test artifacts.
- Inference gate remained disabled. No API-key/model completion was requested, no paid provider fallback was used, and no campaign tokens were consumed.

## Reproduction and root cause

Before the running Python Studio API was restarted with the updated source, the real browser sent:

```text
POST /studio-api/api/v1/providers/groq/health
HTTP 409
sanitized error code: LIVE_CALLS_DISABLED
```

The health route applied the inference opt-in gate before it called the provider's metadata check. This incorrectly treated a non-generative authenticated catalogue read as paid inference. The Groq adapter itself was configured for the right API base and key source; it was never reached in the failing request. The user-facing generic error hid the gate code.

The endpoint is now separated by purpose. `POST /api/v1/providers/groq/health` performs an authenticated model-catalogue check. The distinct `POST /api/v1/providers/groq/test` remains behind the server live-call gate. Regression tests verify the metadata check can run while the inference route still returns `LIVE_CALLS_DISABLED`.

The Groq SDK adapter uses its pinned base `https://api.groq.com/openai/v1`, the authenticated `GET /models` operation, zero retries, and exposes the HTTP status only for an uncached model-list response. The configured model is compared against the returned model IDs. No API key or raw provider response is included in the browser result.

## Browser and saved-key verification

Real Edge Playwright ran against the local app. The final environment-configured check produced:

```text
Case: groq-env-model-check
Checked at: 2026-10-31T08:17:53.463235+00:00
Browser request: POST /studio-api/api/v1/providers/groq/health — HTTP 200
Provider request: GET https://api.groq.com/openai/v1/models — HTTP 200
Result: model_available; configured_model_available=true; error_code=null
Generation route calls: 0
```

Studio displayed **Authenticated · selected model available**, the selected model, check time, and the model IDs returned by the adapter. The verification result did not mark inference as verified.

A second real-browser journey exercised the saved encrypted BYOK path against a separate PostgreSQL database:

1. Opened Add Provider and the dedicated M7 operator unlock dialog.
2. Exchanged a freshly provisioned test operator credential for a 30-minute HttpOnly session and CSRF token.
3. Saved GroqCloud, model `openai/gpt-oss-120b`, and the configured Groq key.
4. Confirmed the key was absent from page text, `localStorage`, and `sessionStorage` after save.
5. Clicked the saved credential card's Test connection action. The Rust coordinator selected the row by the authenticated owner, decrypted it in process, and sent an authenticated GET to the pinned Groq `/models` endpoint. No model-generation route was called.
6. Studio displayed **Authenticated · model available** and a last-check time. A PostgreSQL metadata query showed `provider_id=groq`, the configured model, `status=verified`, `verification_level=model_available`, non-empty ciphertext, and a non-null `last_verified_at`. The recorded database timestamp was `2026-10-31 08:09:09.726504+00`.

The Rust verifier does not currently expose its upstream numeric HTTP status in the credential-verification response. It only reports authenticated/model-available after a successful 2xx response was parsed; the precise upstream status for that saved-key request was therefore not independently recorded. The environment-configured SDK path above did record exact upstream HTTP 200.

Screenshot of the final Studio status: `target/local-full-stack-browser-acceptance/playwright/test-results/local-stack-provider-regis-ae75b--without-invoking-inference-local-stack/groq-metadata-verified.png`.

## Metadata request ledger

Four successful authenticated model-catalogue reads occurred during repeated acceptance verification: three through the Python Agentrix provider adapter and one through the Rust saved-key verifier. Each was a `GET https://api.groq.com/openai/v1/models`; all completed with a model-available result. The final Python request and the saved-key last-verified database timestamp are recorded above. Earlier repeat-run timestamps were not emitted by the original test logger. No provider request IDs or token usage are available for these metadata reads. They are not inference calls and have no completion-token usage.

The initial 409 reproduction stopped before the provider adapter, so it made zero upstream requests.

## Credential and authorization behavior

- Saved keys use AES-256-GCM with a unique nonce and owner/credential/provider associated data. PostgreSQL stores ciphertext and key version; the master key stays outside the database.
- Wrong-key, tampered ciphertext, owner/provider binding, key-version, and fresh-nonce unit tests passed.
- M7 ownership is derived from persisted operator authority; frontend-supplied owner IDs are not trusted. Credential routes remain protected. The session cookie is HttpOnly and SameSite=Strict; mutations require CSRF.
- Invalid provider credentials, timeouts, provider rate limiting, unavailable models, unsupported metadata checks, and vault failures map to fixed sanitized messages. Raw upstream response bodies are not reflected.
- The existing local development transport is loopback HTTP, not TLS. Do not expose it to a network or use it on a shared/untrusted host. Production credential transport still requires HTTPS and real user authentication.
- A saved Groq credential is metadata-verified only. Saved keys are not wired into durable LLM workflow execution. OpenAI, Anthropic, Gemini, and OpenRouter saved-key metadata verification remains explicitly unsupported.

## Checks run

| Check | Result |
|---|---|
| `uv run --offline pytest -q tests/test_groq_provider.py tests/test_studio_provider_reachability.py` with isolated `AGENTRIX_GROQ_RATE_LIMIT_DB` | **36 passed** |
| `npm test -- --run --pool=forks --maxWorkers=1 src/lib/provider-credentials-api.test.ts src/features/providers/providers-page.test.tsx` | **34 passed** |
| `npm run typecheck` | **Passed** |
| `npm run build` | **Passed** |
| `npm run test:e2e -- --grep "provider registry exposes"` | **Passed in real Edge**; browser and upstream HTTP statuses recorded above |
| `npm run test:e2e -- --grep '@byok-metadata'` | **Passed in real Edge**; isolated M7 session, encrypted PostgreSQL save, and metadata verification |
| `cargo fmt --all -- --check` | **Passed** |
| `cargo clippy --locked -p agentrix-coordinator --all-targets -- -D warnings` | **Passed** |
| `cargo test --locked -p agentrix-coordinator --lib` | **48 passed** |
| Standalone `cargo test --locked -p agentrix-coordinator --test postgres_integration encrypted_provider_credentials_are_owner_scoped_and_replaceable -- --exact` | **Blocked**: Cargo could not replace `target/debug/agentrix-coordinator.exe` while the existing coordinator held it open. The browser BYOK journey used a separate isolated PostgreSQL database and verified persisted ciphertext/status directly. |

The source-only provider route regression test also verifies that inference remains denied when the live-call gate is off. No limiter state was reset or bypassed; offline Groq tests used an isolated test limiter file.

## Remaining work

The durable workflow engine does not yet define an executable LLM node, owner-scoped credential reference in workflow input, or safe execution-time credential resolution for worker execution. The visual editor therefore does not offer a saved-provider selector that would appear functional but fail at runtime. Implementing durable BYOK workflow inference remains a separate required slice before the full onboarding goal **Add Provider → Use in Workflow** can be marked complete.

The standalone PostgreSQL integration target should be rerun from a build target directory not locked by the manual-inspection coordinator. This acceptance did not run the full Rust workspace, full Python suite, full frontend suite, or full Playwright application suite.
