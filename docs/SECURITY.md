# Security and trust boundaries

## Threat model
Untrusted inputs: scenario YAML, agent prompts, retrieved documents, model outputs, tool responses, third-party SDKs. Sensitive assets: API keys, tool credentials, customer data, approval records, event logs, and filesystem/network access.

## M1 controls
- Use safe YAML parser with duplicate-key rejection and strict Pydantic schema.
- Reject arbitrary executable code and YAML object tags.
- Enforce size/depth/tool-call/time/event limits.
- Sanitize report paths; write only under configured artifact directory.
- Redact credentials and sensitive fields before logging/persistence.
- Treat registered simulator handlers as trusted developer code; clearly document that arbitrary agent code is **not sandboxed** in M1.
- No localhost server is required in M1.

## M3–M4 controls
- Rust backend uses strong types and explicit error handling; avoid unnecessary `unsafe`. Bound async concurrency, use graceful shutdown, structured `tracing`, and cancellation-safe database/dispatch operations where applicable. Rust memory safety does not remove authorization, protocol, transaction, or logic risks.
- SQLx state transitions and event writes use explicit PostgreSQL transactions; lease fencing is checked on every worker completion. Redis Streams never authorizes work or replaces PostgreSQL truth.
- Authenticate/authorize any remotely reachable API.
- Tool gateway denies unregistered/unauthorized tools by default.
- Sensitive actions require server-side approval state before dispatch.
- Worker isolation via OS/container boundary according to threat model; subprocess alone is not a security sandbox.
- Persist audit records and authorization decisions; define retention and deletion.
- Protect against stale leases, replayed approval tokens, and cross-run idempotency key collisions.

## M5 dashboard
Bind to `127.0.0.1` by default. Protect against XSS in prompts/tool outputs, unsafe file links, and accidental trace disclosure. Do not display secret values.

## Security release gates
Document supported threat model, dependency scanning, secret scanning, privacy handling, and private vulnerability reporting contact. **Owner decision pending:** security contact and license before public release.
