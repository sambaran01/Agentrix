# Multi-provider architecture

The multi-provider initiative extends the existing Python managed boundary. It
does not replace the registry, alter M7 approval semantics, or redefine M8.
`ModelProvider.generate(ModelRequest) -> ModelResponse` remains the async
inference interface; `ModelProviderRegistry` resolves explicitly registered
providers. SDK imports and credentials are resolved lazily at invocation.

## Request and response contract

Requests carry bounded strict JSON, model identity, messages, generation
parameters, optional tool definitions, prior assistant tool calls, and an optional
`StructuredOutputSpec` (`json_object` or named `json_schema`). Tool call IDs are
optional because some providers omit them; adapters must preserve observed IDs
and must not invent upstream IDs. Provider-specific tool continuation metadata is
bounded and capability-gated. Gemini 3 function calls retain Google's opaque
`thought_signature` through managed history and strict replay. The adapter
rejects Gemini 3 function-call responses or continuation history missing the
required signature before returning a usable tool call or issuing the next
request. For parallel function calls it requires the signature on the first
call, matching Google's documented response shape; other adapters reject
metadata they cannot forward. Returning a tool call does not execute it.

Responses normalize text, tool calls, optional observed token usage, provider model
and request identity, finish reason, safety status, and allowlisted scalar metadata.
Missing usage remains unavailable. Provider-native failure bodies are not a
public error contract. Authentication, connection, rate limit, timeout, missing
model, missing optional dependency, unsupported feature, and malformed payload
failures have explicit errors. Cancellation must propagate.

Capabilities describe implemented adapter paths, not universal model support.
Unknown features fail closed before invocation. Conditional features also fail
closed unless the exact selected model has an explicit capability declaration.
Those declarations are operator configuration, not an automatic upstream
probe; a stale or inaccurate declaration can still be rejected by the selected
model. No managed adapter currently exposes streaming.

| Adapter | Protocol | Tools / structured output | Seed | Embeddings |
|---|---|---|---|---|
| OpenAI | Async Chat Completions | Implemented; model must support them | Forwarded | Separate OpenAI adapter |
| Gemini | Async Google Gen AI | Implemented separately; combined tools + JSON rejected; Gemini 3 thought signatures preserved | Forwarded; Gemini 3 rejects temperature/top_p | Separate Gemini adapter |
| Anthropic | Async Messages | Implemented when the exact model declaration enables it | Rejected | No native adapter |
| OpenRouter | OpenAI-compatible Chat Completions | Enabled only by exact model declaration | Enabled only by exact model declaration | No adapter |
| Ollama | Local HTTP chat | Not implemented in managed chat | Forwarded | Separate Ollama adapter |

The Anthropic extra is constrained to SDK 2.x, which selects Messages API
version `2026-10-21`; that version removed `temperature` and `top_p`. The
adapter rejects those settings before constructing a client. Seed is also
unsupported for Anthropic. OpenRouter forwards the shared generation settings
because the routed model's actual capabilities can vary; errors from an
unsupported upstream feature remains an explicit provider failure if the
operator's declaration is stale. `provider_capabilities(provider, model_id)`
returns the concrete capabilities resolved for that exact model; without a
model ID the adapter-level conditional set is returned. Studio uses
`AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES` and
`AGENTRIX_OPENROUTER_MODEL_CAPABILITIES` for the configured model and never
probes a provider to populate the capability display.

All listed chat adapters support system instructions and multi-turn input. A seed
does not promise deterministic upstream inference. Fixed cloud endpoints prevent
ambient base-URL configuration from redirecting configured credentials. Ollama
defaults to loopback and does not download models.

## Embeddings and retrieval

`GeminiEmbeddings` implements the existing embedding interface using
`RETRIEVAL_DOCUMENT` for documents and `RETRIEVAL_QUERY` for queries. Configuration
requires an explicit model and dimension (128 through 3072); returned batches
must have the expected count, dimension, order and finite numeric values. Empty
document batches make no request. A vector profile binds provider, model and
dimensions, so equal vector lengths alone do not permit mixing embedding spaces.
Native embedding support is independent of chat tool or JSON support.

## Recording, replay, evaluation and Studio

Managed calls use the existing session, fault, recording and strict replay paths.
Legacy request/response default shapes remain compatible; additive fields are
persisted only when used. Recording schema v6 carries expanded model evidence;
schema v7 adds opaque Gemini tool-continuation signatures. Readers retain schema
v1–v6 compatibility. Strict replay resolves recorded
interactions and fails closed on missing or mismatched evidence, without invoking
a live provider. It covers Agentrix-managed calls, not arbitrary network calls
made by an agent outside that boundary.

Gemini signatures are provider-generated continuation data, not credentials.
When present, they are persisted inside the local v7 recording so a later managed
turn can be reconstructed. Treat recordings as private artifacts and do not
publish them. The signature is not used for authentication; provider credentials
remain server-side and are not added to model messages.

Evaluation/comparison uses registered provider bindings with the same dataset and
configured request bounds. Fixtures and injected failures demonstrate contract
behavior; only a real invocation establishes live model evidence. Latency, usage,
quality and cost must retain their provenance and availability.

The loopback Studio configures bindings server-side and exposes credential
presence rather than values. Page load reads metadata without inference. A
configured key, registered model, successful reachability check, and successful
inference are distinct states. Live invocation requires the existing server
opt-in and explicit operator action. See [configuration](PROVIDER_CONFIGURATION.md)
and [acceptance evidence](MULTI_PROVIDER_ACCEPTANCE.md).
