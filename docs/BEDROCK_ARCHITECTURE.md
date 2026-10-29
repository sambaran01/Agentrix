# AWS Bedrock provider architecture

## Boundary and API selection

### Authentication boundary

One shared `managed/bedrock_auth.py` helper configures SDK sessions for both
generation and Titan embeddings; it is not a second provider framework.
Explicit `api_key`, `iam`, and `aws_profile` modes select SDK bearer or SigV4
signing. Absent mode preserves legacy SDK behavior. Short- and long-term API
keys use the same mode; no format/lifetime parsing or token refresh is added.

Bearer mode uses a session-local empty SDK credential resolver to avoid
unrelated IAM/SSO/role lookups, while retaining the SDK scoped-token resolver
and bearer signer. API-key and explicit-IAM sessions isolate the profile
setting per session. No global environment modification, dummy AWS credential,
manual Authorization header or custom signer is used. Profile/role mode keeps
the normal credential chain. Credential presence is not authentication proof.

The safe additive Studio `auth_mode` field is an enum, not a token/subtype.
The read-only console explains `.env` selection and never accepts secrets.
SDK service/operation metadata gates bearer compatibility before an API call;
supported control-plane availability checks use bearer auth in API-key mode,
without IAM fallback. Runtime Converse/streaming,
supported InvokeModel adapters and Titan embeddings share the selected signer;
model/API/account compatibility constraints still apply. No live AWS operation
was performed for the authentication acceptance. See
[configuration and limitations](BEDROCK_CONFIGURATION.md).

Bedrock uses Agentrix's existing `ModelProvider` and `ProviderCapabilities`
contracts. The provider lazily constructs official boto3 clients and keeps
synchronous boto3 calls in worker threads; SDK import, credential resolution,
and network access do not happen when the adapter or Studio page is created.

Agentrix selects one declared strategy per model configuration:

| Strategy | Use | Support boundary |
| --- | --- | --- |
| `Converse` | Normalized multi-turn messages, system instructions, tools, and model/API-supported structured output. | Only model families in the built-in compatibility registry or models with an explicit `BedrockModelCapabilities` descriptor. Features still vary by model. |
| `ConverseStream` | Normalized text/tool deltas for a Converse-compatible streaming model. | Explicit streaming capability required. Tool use and streaming are independent; unsupported combinations fail before the API call. |
| `InvokeModel` | Model families whose request/response JSON schema has a tested adapter. | The strategy and family schema are explicit. Unknown families are rejected. There is no fallback after an API error. |

AWS documents `Converse` as a shared interface for models that support
messages, while `InvokeModel` accepts model-specific JSON bodies. The APIs and
features available vary by model, endpoint, region, and account; the word
"Bedrock" does not imply universal compatibility. Check AWS's [model/API
compatibility matrix](https://docs.aws.amazon.com/bedrock/latest/userguide/models-api-compatibility.html)
and [Converse documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/conversation-inference.html)
when choosing a model.

The built-in registry is intentionally conservative. Explicit descriptors can
add a configured model ID and capabilities, but declaring a feature is an
operator assertion, not an AWS availability check. Unsupported request
features fail before credentials or inference are accessed. Account/region
availability is a separate, explicit Bedrock control-plane request. Studio
does not probe a model when a page loads.

## Converse normalization

Agentrix maps provider-neutral messages to Bedrock message and system blocks,
including assistant tool-call history and tool results with the provider's
original tool-use ID. Tool arguments must be bounded JSON objects. Returned
tool-use IDs are preserved; Agentrix does not generate IDs. Usage is populated
only from returned `usage` fields. Finish reasons, model identifier, and AWS
request ID are retained when present. Safety/interruption/error responses do
not become ordinary empty success responses.

Converse structured outputs use the Bedrock output-format feature only for a
declared supported model. Tool calling and structured output are capabilities,
not assumptions based on provider name.

## Streaming and cancellation

`ConverseStream` deltas are exposed as typed `BedrockStreamEvent` values.
Partial tool arguments remain strings until the corresponding block completes;
callers must not parse or execute incomplete arguments. Stream consumers should
stop promptly on cancellation and close the event stream. Agentrix cannot
guarantee cancellation of a boto3 HTTP operation already running in a worker
thread; botocore connect/read timeouts still bound the underlying transport.
The managed `generate` boundary remains the recorded/replayed operation. Direct
stream iteration is not represented as a sequence of replayable partial
recording events unless an API explicitly records the final normalized result.

## InvokeModel families

InvokeModel does not define one universal text-generation body. Each supported
family adapter owns its schema and normalizer. The configured `invoke_family`
must name an implemented family. Models that require a different prompt
format, response schema, token field, tool protocol, or multimodal payload are
unsupported until a tested adapter is added. Invocation failures are
classified and surfaced; Agentrix never retries them by changing API family.

`InvokeModelWithResponseStream` and bidirectional streaming are not included in
the initial adapter. ConverseStream is the only normalized streaming strategy
where model capability is declared.

## Embeddings and vector-space identity

`BedrockEmbeddings` currently uses Amazon Titan Text Embeddings V2 through
`InvokeModel`. Its `EmbeddingProfile` includes provider, model ID, and
dimensions; indexes must use the same profile for both documents and queries.
The adapter accepts the documented 256, 512, and 1,024 output dimensions and
rejects any response of another size. AWS lists 1,024 as the default vector
size; see [Titan Text Embeddings](https://docs.aws.amazon.com/bedrock/latest/userguide/titan-embedding-models.html).

The existing synchronous embedding contract issues one request per input text
because Titan's synchronous request contains one `inputText`. Batches are
bounded, ordered, sequential requests; they are not a server-side batch
inference job. RAG/vector-store configuration must pin the full profile and
must not mix Titan dimensions or another model's vectors in the same index.

## Credential, availability, and safety model

The SDK uses boto3's standard credential provider chain, optionally with a
named profile and region. Boto3 supports environment credentials, shared
profiles, role/identity-center credentials, web identity, container roles, and
instance roles; see [Boto3 credentials](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html).
Agentrix does not accept AWS keys in model requests or persist credentials in
managed recordings. SDK-owned Bedrock and Bedrock Runtime clients set
`ignore_configured_endpoint_urls=True` so ambient `AWS_ENDPOINT_URL*` and
profile endpoint overrides cannot silently redirect signed prompt and embedding
requests. The adapter has no custom endpoint option; tests should inject a
client. This uses botocore's documented [endpoint override control](https://docs.aws.amazon.com/botocore/latest/reference/config.html).
Studio reports local credential-source hints only; this does not prove that
credentials are valid, that an identity is authorized, or that a model can be
invoked. Configured model IDs are omitted when they equal a locally configured
AWS credential environment value, preventing accidental credential echo in
the Studio provider response.

The explicit model-availability action uses AWS's
`GetFoundationModelAvailability` control-plane operation to report region,
entitlement, authorization, and agreement status when returned. This is not a
model invocation. A successful status response is not proof that `bedrock:InvokeModel`
is allowed or that generation succeeds. See the [AWS operation reference](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_GetFoundationModelAvailability.html).
The separately gated **Test connection** action makes one bounded model
invocation and may incur charges. AWS notes additional account/model access
prerequisites in its [model-access guide](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html).

Errors expose stable classifications, not raw prompts, AWS messages, request
bodies, or credential values. Request IDs are retained only as safe provider
correlation metadata. Botocore retries are disabled at the SDK layer; any
Agentrix retry loop is explicit and bounded to retryable classifications.

## AWS API references reviewed

- [Bedrock API compatibility by model](https://docs.aws.amazon.com/bedrock/latest/userguide/models-api-compatibility.html)
- [Converse](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse.html)
- [ConverseStream](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse_stream.html)
- [InvokeModel](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/invoke_model.html)
- [GetFoundationModelAvailability](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_GetFoundationModelAvailability.html)
- [Boto3 credential chain](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html)
- [Titan Text Embeddings V2](https://docs.aws.amazon.com/bedrock/latest/userguide/titan-embedding-models.html)
