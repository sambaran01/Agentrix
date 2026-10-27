# Ollama chat provider

Agentrix talks to an existing Ollama server and an already installed model.
**Agentrix never installs Ollama, pulls a model, or downloads model weights.**
Install and start Ollama yourself using its official setup instructions, and
choose a model already present in `ollama list`. The adapter's read-only
`GET /api/tags` operation can check availability without loading a model.

Install the optional Python transport with `pip install 'agentrix[ollama]'`
(source checkout: `uv sync --all-packages --extra ollama`). Core SDK imports do
not import HTTPX, OpenAI, or an Ollama SDK. No Ollama Python SDK is required.

```python
from agentrix import Agentrix, ModelMessage, ModelRequest, OllamaProvider

app = Agentrix()
provider = OllamaProvider(
    endpoint="http://127.0.0.1:11434",
    model="your-installed-model:tag",
    timeout_seconds=30,
    max_retries=0,
)
app.register_model_provider("local", provider)

# In an async function, explicitly check the selected model:
# await provider.health_check()
# In a registered async agent, use the managed boundary:
# response = await context.models.generate("local", ModelRequest(
#     model="your-installed-model:tag",
#     messages=(ModelMessage(role="user", content="Reply with OK."),),
# ))
```

`model` is optional on the adapter; `ModelRequest.model` always selects the
request model. If configured on the adapter, the two must match exactly.
`await provider.list_models()` returns installed model names.
`await provider.health_check(model="name:tag")` checks the endpoint and rejects
an absent model with `ProviderModelNotFoundError`. Names match exactly; use
the tag returned by the server. A chat 404 also returns that typed error.
Neither operation attempts installation or fallback.

Only credential-free loopback HTTP(S) endpoints are accepted. URL credentials,
queries, fragments and paths are rejected. The default client ignores proxy
environment settings and redirects. An injected HTTPX `AsyncClient` remains
owned by its caller; use a transport without internal retries to preserve the
adapter's retry bound.

Each attempt has an HTTP timeout and an outer asyncio timeout.
`max_retries` is an integer from 0 through 5; total attempts are at most
`max_retries + 1`. Timeouts, transport failures, 429 and 5xx may retry;
malformed replies and other HTTP statuses do not. Retries can repeat model
generation; no exactly-once inference guarantee is made. Cancellation propagates.
Errors omit response bodies, endpoint details, prompts and raw exceptions.
Responses are limited to 256 KiB before JSON parsing.
Invalid JSON, including parser recursion failures from deeply nested JSON within
that byte limit, fails as `MalformedModelResponseError` without retries.

The adapter sends `POST /api/chat` with `stream: false`. It supports text chat
using system/user/assistant messages and generation options temperature, top_p,
max_tokens (mapped to num_predict), seed and stop. It rejects tools, tool-role
messages, developer-role messages, named messages and tool call IDs before
HTTP. Returned tool calls also fail closed. `provider_capabilities(provider)`
reports `streaming=False`, `tool_calls=False`, `model_listing=True` for this
adapter. Upstream Ollama features do not imply managed adapter support.
Legacy third-party providers still only need `generate`; capability discovery
returns conservative defaults when they provide no capability declaration.

Returned model identity comes only from the response. Ollama does not provide
a request ID in this contract; it remains absent. Usage is available only when
both non-negative integer `prompt_eval_count` and `eval_count` are returned.
Input/output counts are observed; total is their arithmetic sum. Missing or
partial counts leave the whole usage object unavailable. Cost is unavailable.
Latency is measured by the existing managed boundary, independently of Ollama's
duration fields. No token count or timing is estimated.

Use `context.models.generate` for managed recording/replay. Strict replay
consumes recorded responses and never calls Ollama, including when recordings
are missing or unavailable. Direct `provider.generate` calls are outside that
managed boundary. Current verification uses HTTPX mock transports; no real local
model or server has been verified by this task.

Official protocol references: [chat](https://docs.ollama.com/api/chat) and
[installed model list](https://docs.ollama.com/api/tags).
