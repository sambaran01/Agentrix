# Local Studio API security and limits

The Python Studio server is an unauthenticated local development service. Its safety
boundary is loopback-only access plus strict operation allowlists; it is not intended
for LAN, shared-host, or production exposure.

## Trust boundaries

- The server owner controls scenario, run, recording, artifact, origin, and provider
  settings. Browser input never controls a filesystem path or plugin import.
- Scenario YAML and request JSON are treated as untrusted. Scenario files are scanned
  at startup, constrained by item/directory limits, checked for links, and validated by
  the SDK loader. Browser operations identify an already registered scenario by slug.
- Installed agent entry points are trusted local Python code. They run in-process and
  are **not sandboxed** by Studio. Install only agent packages you trust. An agent may
  have its own network or filesystem access; loopback binding does not constrain code
  it runs.
- Provider bindings and secrets remain server-side. Metadata responses include only
  adapter, registered model IDs, capabilities, health (`not_checked`), and whether a
  secret is configured. Health checks require an explicit user request and only call
  model-list APIs for adapters that advertise that capability.
- Studio does not log request bodies or exception details. Errors use generic stable
  codes and messages to avoid reflecting prompts, paths, credential values, or stack
  traces.

## Network controls

`agentrix studio serve` accepts only a loopback IP literal and rejects DNS names and
all non-loopback addresses before starting Uvicorn. Uvicorn access logging and reload
are disabled. Trusted Host middleware accepts loopback hostnames/IPs. The API sends
`nosniff`, frame denial, restrictive content-security policy, and `no-store` headers.
It does not enable CORS. Every state-changing method requires exactly one `Origin`
matching an explicitly configured local origin. A missing, duplicate, or mismatched
origin is rejected.

These controls do not replace host firewalling or OS process isolation. Do not tunnel
the port, proxy it to a remote host, or expose it through a shared network.

## Resource bounds

The defaults and hard maxima are:

| Resource | Bound |
| --- | --- |
| Request body | 1 MiB maximum; streamed bodies are buffered only to this limit. |
| Concurrent long-running operations | 2 by default, configurable up to 8. |
| Operation deadline | 60 seconds by default, configurable from 0.1 to 300 seconds. |
| Scenario catalog | 256 valid files and 4,096 scanned directories. |
| Scenario faults/assertions | 32 faults and 100 assertions. |
| Provider metadata | 64 rows total: at most 62 custom bindings plus two built-in rows. |
| RAG evaluation | 100 samples per request. |
| Comparison | 8 targets and 100 sample/trial/target provider calls. |
| Groundedness judge | 1 model call, 16 evidence documents, and 48 KiB query/answer/evidence. |
| RAG and groundedness artifact | 1 MiB, canonical schema-v1 JSON. |

Operations are cancelled when the client disconnects or the server deadline expires;
provider adapters must cooperate with async cancellation. A cancelled model comparison
persists the SDK's partial result before returning a sanitized cancellation response.
Cancellation cannot undo an external side effect that already committed. Simulation
uses the SDK's documented invocation/effect/response semantics.

## Provider calls

Configured live providers are shown in metadata without making a call. Live calls need
both server-side provider configuration and the explicit startup flag
`--allow-live-provider-calls`. OpenAI needs `OPENAI_API_KEY` and a configured
`AGENTRIX_OPENAI_MODEL`; Ollama uses `AGENTRIX_OLLAMA_MODEL` and
`AGENTRIX_OLLAMA_ENDPOINT`, whose endpoint must be loopback. Never put secrets in Studio
request JSON. The one-token test uses the fixed prompt `Reply with OK.`, caps output at
one token, omits response text, and checks installed models before generation for
model-list adapters. A missing local model is rejected without a pull. Groundedness
judging explicitly sends the supplied query, candidate answer, and retrieved evidence
to the chosen provider; its local artifact excludes those inputs and raw response
text. Both actions require the global live-call flag, and the browser requires a
separate confirmation for the one-token test. Disable live calls for automated UI
tests and use injected deterministic providers in unit tests.

The API is a local developer convenience, not an authentication or isolation boundary
for untrusted local users or installed Python plugins.
