# Provider configuration

Provider SDKs are optional. From a checkout, install only the needed extra:

```powershell
uv sync --locked --all-packages --extra gemini
```

Installed-package equivalents are `agentrix[openai]`, `agentrix[gemini]`,
`agentrix[anthropic]`, `agentrix[openrouter]`, `agentrix[groq]` and `agentrix[ollama]`.
Gemini uses `google-genai`; Anthropic uses `anthropic`; OpenRouter reuses the
`openai` SDK with its own credential and fixed endpoint. Installing an extra
does not grant approval for paid calls. The `rag` aggregate also installs Chroma;
its existing security blocker is independent of these provider extras.

Configure credentials in the server process through your local secret mechanism.
Do not paste keys into source, scenarios, browser fields, reports, or test output.
The variables below name settings; no credential value is needed in an artifact.

For a local PowerShell session, configure Gemini without writing the key into the
repository:

```powershell
$env:GEMINI_API_KEY = "YOUR_KEY"
$env:AGENTRIX_GEMINI_MODEL = "gemini-3.8-flash"
$env:AGENTRIX_GEMINI_EMBEDDING_MODEL = "gemini-embedding-001"
```

This example uses Google's currently listed stable model. Check the
[Gemini models page](https://ai.google.dev/gemini-api/docs/models) for current
availability and account access. The Gemini live acceptance suite requires the
chat model variable to be explicitly set to its fixed approved model before any
call. It also requires the embedding model variable to explicitly select
`gemini-embedding-001`; selecting either model alone cannot unlock the live suite.

| Provider | Credential variable | Studio model variable | Endpoint |
|---|---|---|---|
| OpenAI | `OPENAI_API_KEY` | `AGENTRIX_OPENAI_MODEL` | `https://api.openai.com/v1` |
| Gemini | `GEMINI_API_KEY` | `AGENTRIX_GEMINI_MODEL` | `https://generativelanguage.googleapis.com`, `v1beta` |
| Anthropic | `ANTHROPIC_API_KEY` | `AGENTRIX_ANTHROPIC_MODEL` | `https://api.anthropic.com` |
| OpenRouter | `OPENROUTER_API_KEY` | `AGENTRIX_OPENROUTER_MODEL` | `https://openrouter.ai/api/v1` |
| GroqCloud | `GROQ_API_KEY` | `AGENTRIX_GROQ_MODEL` | `https://api.groq.com/openai/v1` (pinned) |
| Ollama | None | `AGENTRIX_OLLAMA_MODEL` | `AGENTRIX_OLLAMA_ENDPOINT`, default `http://127.0.0.1:11434` |

The following model IDs were checked against official provider pages on
2026-10-27. They are examples, not defaults; availability, capability and price
depend on provider/account and may change:

| Provider | Example model ID | Source |
|---|---|---|
| Gemini | `gemini-3.8-flash` | [Google model docs](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash) |
| Anthropic direct | `claude-sonnet-5-5` | [Anthropic model status](https://platform.claude.com/docs/en/about-claude/model-deprecations) |
| OpenRouter | `openai/gpt-6.1-terra-pro` | [OpenRouter model guide](https://openrouter.ai/openai/) |

Use an exact model ID supported by your account; the SDK does not choose models
or pricing for you. Studio registers a model binding only when its model
variable is valid; credential presence alone is insufficient.
Missing cloud credentials fail when invoked. OpenRouter does not fall back to
`OPENAI_API_KEY`. Model-dependent tools and structured output can be rejected
upstream even when the adapter implements request conversion.

Anthropic and OpenRouter features marked conditional are **fail-closed**. The
selected model must have an explicit capability declaration before Agentrix
will send a request containing tools, structured output, or a seed. The Studio
server accepts these comma-separated, server-side declarations for its one
configured model per provider:

```powershell
$env:AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES = "tool_calls,structured_outputs"
$env:AGENTRIX_OPENROUTER_MODEL_CAPABILITIES = "tool_calls,structured_outputs,seed"
```

Only include features confirmed for that exact model by its provider. An unset
variable leaves conditional features unconfigured; an explicitly empty value
declares that the configured model has none. Unknown or duplicate names fail
Studio startup. The declaration is local configuration, not an automatic
provider probe or independent proof that the upstream model supports the
feature. Adapter users can pass the same exact model-to-feature mapping through
the `model_capabilities` constructor argument. `provider_capabilities(provider,
model_id)` returns the resolved capability set; without `model_id`, it reports
the adapter-level conditional capabilities.

## Direct SDK use

```python
from agentrix.managed.gemini import GeminiProvider
from agentrix.managed.providers import ModelProviderRegistry

providers = ModelProviderRegistry()
providers.register("gemini", GeminiProvider(timeout_seconds=20.0, max_retries=0))
```

Registration makes no request. Call the registered provider through the existing
managed session to retain fault/recording/replay behavior. Direct `generate`
calls bypass session recording and are used only by the explicit live smoke
harness. Configure request token bounds and timeout for every live experiment.
Chat adapter retries default to zero; retry policy is explicit and bounded.

The existing support-policy example's `AGENTRIX_MODEL_PROVIDER` switch still
accepts only `offline` or `openai`; it is not a universal provider selector.
Register Gemini/Anthropic/OpenRouter through the managed registry or configure
the corresponding Studio binding for comparison and judging.

## Gemini retrieval embeddings

```powershell
$env:AGENTRIX_EMBEDDING_PROVIDER = "gemini"
$env:AGENTRIX_EMBEDDING_MODEL = "gemini-embedding-001"
$env:AGENTRIX_EMBEDDING_DIMENSION = "768"
$env:AGENTRIX_GEMINI_EMBEDDING_MODEL = "gemini-embedding-001"
```

The same `GEMINI_API_KEY` supplies authentication. These settings select an
embedding implementation and profile; they do not perform an embedding request.
Use a fresh vector collection or re-embed the entire corpus when provider,
model or dimension changes. The Gemini adapter accepts dimensions 128–3072;
the selected upstream model must support the requested dimension. Anthropic and
OpenRouter have no native Agentrix embedding adapter.

Gemini 3 models do not accept managed `temperature` or `top_p` generation
parameters; Anthropic SDK 2.x also removes those parameters for API version
`2026-10-21`. Both adapters reject unsupported settings before network access.
Google's
published Gemini 3.8 Flash rates through December 31, 2026 are $0.75/M input and
$3.75/M output tokens; rates change to $1.50/M and $7.50/M on January 1, 2027.
The pricing page does not currently list `gemini-embedding-001`; check account
limits and embedding pricing before a live run. See
[Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing).

## Studio and live verification

`uv run agentrix studio serve` starts the loopback service. Its explicit
`--allow-live-provider-calls` flag permits configured live bindings. See
[Studio API](STUDIO_API.md) for the confirmation flow. Provider selection must
not enable calls on page load. Never send provider
credentials to the browser. Credential presence is not authentication, quota,
model-availability, or reachability evidence.

The separate Gemini acceptance suite requires both
`AGENTRIX_RUN_GEMINI_LIVE=1`, a configured non-blank `GEMINI_API_KEY`, and the
explicit chat and embedding model selections above. Normal pytest excludes
`live` tests. An absent or different model selection skips the entire live
suite, including the standalone embedding test.
Read [the acceptance gate](MULTI_PROVIDER_ACCEPTANCE.md) before enabling it;
this gate does not authorize Anthropic or OpenRouter paid calls.

## GroqCloud GPT-OSS Campaign C limits

Campaign C's supplied dashboard snapshot for `openai/gpt-oss-120b` reports
30 RPM, 1,000 RPD, 8,000 TPM and 200,000 TPD. Those figures are not guaranteed
provider quotas. The Agentrix application additionally clamps this model to
10 RPM, 100 requests/day, 4,000 TPM, 40,000 tokens/day and one concurrent
request. It reserves estimated request tokens plus the output cap before a
call, reconciles observed prompt/completion usage (including reasoning tokens),
and retains the reservation when usage is unavailable. Retries default to
zero. Rate state is shared by local processes through a persistent SQLite
ledger; use the same `AGENTRIX_GROQ_RATE_LIMIT_DB` path and stable
`AGENTRIX_GROQ_ACCOUNT_ID` across local workers if the API key may rotate.
These counters are local safety budgets, not exact provider quota balances.
Live `Retry-After`/Groq headers and provider errors can impose additional
cooldown. The first live Campaign C batch remains capped at five requests and
requires explicit approval for that batch.
