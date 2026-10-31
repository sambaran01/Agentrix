# Provider credential security

Status: **PARTIAL — encrypted, operator-scoped credential CRUD and Groq metadata verification are implemented and locally browser-verified; saved-key inference is not connected.** This is a local-operator feature, not multi-tenant authentication or production BYOK readiness.

## Data flow and trust boundary

Studio exchanges the provisioned M7 operator credential once at `POST /v1/provider-sessions`. The coordinator derives the owner from persisted operator authority, then issues a 30-minute HttpOnly, SameSite=Strict session cookie plus an in-memory CSRF token. The browser keeps neither the operator token nor a provider key in local/session storage. Mutations require both that session and CSRF token. The coordinator derives `owner_credential_id` server-side; requests cannot select an owner. It encrypts a new secret before inserting it into PostgreSQL. List, create, update, delete, and verification responses contain only credential metadata; no route returns ciphertext or plaintext. Browser mutation requests retain the coordinator's loopback Host and Origin checks.

Supported credential provider identifiers are `groq`, `openai`, `anthropic`, `gemini`, and `openrouter`. Saved-key metadata verification is currently implemented for Groq only. The other provider entries can be stored and managed but return an explicit unsupported-verification result; they are not validated as usable inference configurations. Local Ollama, Bedrock, arbitrary OpenAI-compatible URLs, and custom endpoints are not supported by this credential API.

## Encryption and key operation

The coordinator uses `ring` AES-256-GCM, a fresh 96-bit random nonce per encryption, and authenticated associated data containing the owner UUID, credential UUID, provider ID, and format version. PostgreSQL stores ciphertext, nonce, key version, and metadata. There is no plaintext fallback. Ciphertext tampering, a wrong key, or a mismatched owner/provider/credential fails authentication. Request keys are wrapped in zeroizing buffers; keyring memory is zeroized on drop.

Configure one 32-byte key as 64 hexadecimal characters outside PostgreSQL:

```powershell
$env:AGENTRIX_CREDENTIAL_MASTER_KEY = '<64-hex-characters>'
```

For a planned rotation, configure versioned values `AGENTRIX_CREDENTIAL_MASTER_KEY_V1`, `AGENTRIX_CREDENTIAL_MASTER_KEY_V2`, etc., set `AGENTRIX_CREDENTIAL_ACTIVE_KEY_VERSION` to the new version, restart the coordinator, then call authenticated `POST /v1/provider-credentials/rotate-key`. The operation re-encrypts that operator's rows in one database transaction. Verify the rotated count and an independently backed-up database before removing old keys. Do not remove an old key before rotation succeeds. The unversioned `AGENTRIX_CREDENTIAL_MASTER_KEY` is treated as version 1 for compatibility. The local operator identity is part of AAD and ownership; changing the operator credential does not migrate saved credentials.

Missing or malformed key configuration fails closed. No key is generated automatically and no key is stored in the database. Protect environment configuration/secret files with OS access controls and backups. This implementation does not yet supply a managed secret-store integration, unattended key escrow, or multi-tenant key hierarchy.

## Transport, authentication, and UI handling

The operator token exists only in the unlock input and request handling, then is cleared. Subsequent credential calls use `credentials: include`, `cache: no-store`, and `X-Agentrix-CSRF`; they do not send the operator bearer token. The API client rejects metadata containing known secret-bearing fields. Successful submissions clear the key input and user-facing errors use fixed, sanitized messages. Lock revokes the in-memory session.

The development Studio currently uses loopback HTTP. HTTP is **not TLS** and does not protect credentials from a local process able to observe the connection. Keep the coordinator bound to loopback, do not expose its port to a network, and do not use this mode on a shared or untrusted machine. Production credential submission requires HTTPS, a secure origin, and real authentication/authorization; those production controls are not established by this local-only implementation. Certificate verification must remain enabled. Arbitrary custom endpoints are omitted, so this feature does not create a user-controlled SSRF/credential-forwarding route.

The existing operator token is a local M7 authorization boundary. It is not a multi-user identity provider. The dashboard's “Local Operator” label is not evidence of multi-tenant authentication.

## Inference and connection-check limitation

Saved Groq credentials are decrypted only in the Rust coordinator request and verified through the pinned `GET https://api.groq.com/openai/v1/models` endpoint. The backend distinguishes endpoint reachability, credential authentication, and selected-model availability, records the last successful metadata verification, marks the authorization header sensitive, applies a timeout, disallows redirects, caps response size, and returns no provider response body. This is **not inference verification**. Existing Python provider cards still use the configured server-side `GROQ_API_KEY` and selected model for their independent metadata check. The live inference gate remains enabled as configured and the inference route remains gated. No generation request was made in this acceptance.

Saved keys are still **not** wired into a durable workflow LLM node or the Python managed generation adapter. Do not interpret metadata verification as workflow usability.

## Security regression evidence

The coordinator module tests exercise fresh nonces, successful decryption, wrong-key rejection, tampered ciphertext rejection, owner/provider AAD binding, malformed key rejection, key-version behavior, and re-encryption with the active key. Route tests confirm provider credential routes fail closed without operator authority and validate unsupported providers/model identifiers. Frontend tests verify safe API metadata parsing and rejection of secret-bearing response fields. The Rust library checks and targeted frontend tests are recorded in `docs/AGENTRIX_VISUAL_BUILDER_ACCEPTANCE.md`.

The local browser acceptance journey created an M7 session, saved a Groq key through the UI into a separate PostgreSQL database, tested it through the encrypted credential route, and observed `verified/model_available`. A separate SQL query confirmed the persisted row contains non-empty ciphertext, the selected model, and a successful verification timestamp. Rust crypto tests cover fresh nonces, wrong-key/tamper/AAD rejection, and key versions. The standalone `postgres_integration` test could not be run because Cargo attempted to replace the debug coordinator executable while the existing coordinator process held it open; the real browser/database journey is the DB integration evidence for this task, not a claim that the entire integration suite passed.

The development Studio uses loopback HTTP, not TLS. This remains a local-only limitation and must not be exposed on a shared or untrusted network.
