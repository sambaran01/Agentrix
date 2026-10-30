"""Provider contracts, deterministic fake provider, and optional OpenAI adapter."""

import asyncio
import importlib
import json
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Protocol, cast

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ManagedCallError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    TokenUsage,
)
from agentrix.scenarios.models import JsonValue

_OPENAI_API_BASE_URL = "https://api.openai.com/v1"


class ModelProvider(Protocol):
    async def generate(self, request: ModelRequest, /) -> ModelResponse: ...


@dataclass(frozen=True)
class ProviderCapabilities:
    """Adapter capabilities; conditional features require a model-specific check."""

    streaming: bool = False
    tool_calls: bool = False
    model_listing: bool = False
    system_instructions: bool = False
    multi_turn: bool = False
    structured_outputs: bool = False
    embeddings: bool = False
    supports_seed: bool = False
    conditional_capabilities: tuple[str, ...] = ()
    continuation_metadata: tuple[str, ...] = ()
    endpoint_check: bool = False


def provider_capabilities(
    provider: object, model_id: str | None = None
) -> ProviderCapabilities:
    """Return adapter capabilities or the resolved capabilities for one model.

    Conditional capabilities are omitted from the model-specific result when
    the provider has no explicit capability declaration for that model.
    """
    capabilities = getattr(provider, "capabilities", None)
    base = (
        capabilities
        if isinstance(capabilities, ProviderCapabilities)
        else ProviderCapabilities()
    )
    if model_id is None:
        return base
    return _resolve_provider_capabilities(provider, model_id, base)[0]


def _resolve_provider_capabilities(
    provider: object, model_id: str, base: ProviderCapabilities
) -> tuple[ProviderCapabilities, frozenset[str]]:
    if not base.conditional_capabilities:
        return base, frozenset()
    resolver = getattr(provider, "capabilities_for_model", None)
    if not callable(resolver):
        return replace(base, conditional_capabilities=()), frozenset(
            base.conditional_capabilities
        )
    resolved = resolver(model_id)
    if resolved is None:
        return replace(base, conditional_capabilities=()), frozenset(
            base.conditional_capabilities
        )
    if not isinstance(resolved, ProviderCapabilities):
        raise TypeError("model capability resolvers must return ProviderCapabilities")
    if resolved.conditional_capabilities:
        raise TypeError("model capability resolvers must return concrete capabilities")
    return resolved, frozenset()


def _freeze_model_capabilities(
    model_capabilities: Mapping[str, tuple[str, ...]] | None,
    *,
    conditional_capabilities: tuple[str, ...],
) -> Mapping[str, frozenset[str]]:
    if model_capabilities is None:
        return MappingProxyType({})
    if not isinstance(model_capabilities, Mapping) or len(model_capabilities) > 64:
        raise ValueError("model_capabilities must map at most 64 model IDs")
    allowed = frozenset(conditional_capabilities)
    frozen: dict[str, frozenset[str]] = {}
    for model_id, features in model_capabilities.items():
        if (
            not isinstance(model_id, str)
            or not model_id.strip()
            or model_id != model_id.strip()
            or len(model_id) > 256
            or any(ord(character) < 32 for character in model_id)
        ):
            raise ValueError("model capability keys must be safe model IDs")
        if (
            not isinstance(features, tuple)
            or len(features) > len(allowed)
            or any(
                not isinstance(feature, str) or feature not in allowed
                for feature in features
            )
            or len(set(features)) != len(features)
        ):
            raise ValueError("model capabilities must be unique declared feature names")
        frozen[model_id] = frozenset(features)
    return MappingProxyType(frozen)


def _effective_model_capabilities(
    capabilities: ProviderCapabilities, features: frozenset[str]
) -> ProviderCapabilities:
    return replace(
        capabilities,
        tool_calls=capabilities.tool_calls or "tool_calls" in features,
        structured_outputs=(
            capabilities.structured_outputs or "structured_outputs" in features
        ),
        supports_seed=capabilities.supports_seed or "seed" in features,
        conditional_capabilities=(),
    )


def require_provider_capabilities(provider: object, request: ModelRequest) -> None:
    """Reject unsupported request features before credential or network access."""
    base_capabilities = provider_capabilities(provider)
    capabilities, unresolved_conditional = _resolve_provider_capabilities(
        provider, request.model, base_capabilities
    )
    if any(message.role in ("system", "developer") for message in request.messages):
        if not capabilities.system_instructions:
            raise ProviderCapabilityError("system instructions")
    if len(request.messages) > 1 and not capabilities.multi_turn:
        raise ProviderCapabilityError("multi-turn conversations")
    if request.tools or any(message.tool_calls for message in request.messages):
        if not capabilities.tool_calls:
            raise ProviderCapabilityError(
                "tool calls",
                model_specific="tool_calls" in unresolved_conditional,
            )
    if request.response_format is not None:
        if not capabilities.structured_outputs:
            raise ProviderCapabilityError(
                "structured outputs",
                model_specific="structured_outputs" in unresolved_conditional,
            )
    if request.parameters.seed is not None:
        if not capabilities.supports_seed:
            raise ProviderCapabilityError(
                "seeded generation", model_specific="seed" in unresolved_conditional
            )
    supported_continuation_metadata = set(capabilities.continuation_metadata)
    if any(
        key not in supported_continuation_metadata
        for message in request.messages
        for call in message.tool_calls
        for key in call.provider_metadata
    ):
        raise ProviderCapabilityError("provider-specific tool continuation metadata")


class DuplicateModelProviderError(ValueError):
    pass


class ModelProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ModelProvider] = {}

    def register(self, name: str, provider: ModelProvider) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Model provider name must not be blank.")
        if name in self._providers:
            raise DuplicateModelProviderError(
                f"Model provider {name!r} is already registered."
            )
        if not callable(getattr(provider, "generate", None)):
            raise TypeError("Model providers must provide an async generate method.")
        self._providers[name] = provider

    def get(self, name: str) -> ModelProvider:
        try:
            return self._providers[name]
        except KeyError:
            raise ProviderConfigurationError(
                "The requested model provider is not registered."
            ) from None


class DeterministicFakeProvider:
    """Return a configured response by model ID without network calls."""

    capabilities = ProviderCapabilities(
        tool_calls=True,
        system_instructions=True,
        multi_turn=True,
        structured_outputs=True,
        supports_seed=True,
        continuation_metadata=("gemini_thought_signature",),
    )

    def __init__(self, responses: Mapping[str, ModelResponse]) -> None:
        if not responses or any(not key.strip() for key in responses):
            raise ValueError(
                "Fake provider requires non-empty model response fixtures."
            )
        self._responses = dict(responses)

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        try:
            response = self._responses[request.model]
        except KeyError:
            raise ProviderConfigurationError(
                "No offline response fixture matches this model."
            ) from None
        return response.model_copy(deep=True)


def _import_openai_async_client() -> object:
    try:
        module = importlib.import_module("openai")
    except ImportError:
        raise OptionalProviderDependencyError() from None
    return cast(Any, module).AsyncOpenAI


class OpenAIProvider:
    """OpenAI Chat Completions adapter; construction opts into live calls."""

    capabilities = ProviderCapabilities(
        tool_calls=True,
        endpoint_check=True,
        system_instructions=True,
        multi_turn=True,
        structured_outputs=True,
        supports_seed=True,
    )

    def __init__(
        self,
        *,
        api_key_env: str = "OPENAI_API_KEY",
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        client: object | None = None,
    ) -> None:
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive.")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 through 5.")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ValueError("api_key_env must name an environment variable.")
        self._api_key_env = api_key_env
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._client = client

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        require_provider_capabilities(self, request)
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to use "
                    "the OpenAI provider."
                )
            try:
                factory = cast(Callable[..., object], _import_openai_async_client())
            except ImportError:
                raise OptionalProviderDependencyError() from None
            client = factory(
                api_key=api_key,
                base_url=_OPENAI_API_BASE_URL,
                timeout=self._timeout_seconds,
                max_retries=self._max_retries,
            )
            self._client = client

        try:
            configured_client = _client_with_retry_policy(
                client, max_retries=self._max_retries
            )
            raw = await _create_chat_completion(
                configured_client, request, timeout=self._timeout_seconds
            )
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            _raise_provider_error(error)
        return _parse_openai_response(raw)

    async def check_endpoint(self) -> None:
        """Make one bounded, non-generative request to the model catalog."""
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to check "
                    "the OpenAI endpoint."
                )
            try:
                factory = cast(Callable[..., object], _import_openai_async_client())
                client = factory(
                    api_key=api_key,
                    base_url=_OPENAI_API_BASE_URL,
                    timeout=self._timeout_seconds,
                    max_retries=0,
                )
            except ManagedCallError:
                raise
            except Exception:
                raise ProviderConfigurationError(
                    "The OpenAI client could not be configured."
                ) from None
            self._client = client

        from agentrix.managed.errors import (
            ProviderEndpointProbeError,
            endpoint_reachability_from_error,
        )

        try:
            configured_client = _client_with_retry_policy(client, max_retries=0)
            configured_client = cast(Any, configured_client).with_options(
                timeout=self._timeout_seconds
            )
            async with asyncio.timeout(self._timeout_seconds):
                async with cast(
                    Any, configured_client
                ).with_streaming_response.models.list() as response:
                    status_code = response.status_code
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            raise ProviderEndpointProbeError(
                endpoint_reachability_from_error(error)
            ) from None
        if not 200 <= status_code < 300:
            raise ProviderEndpointProbeError(endpoint_reachable=True)


def _client_with_retry_policy(client: object, *, max_retries: int) -> object:
    with_options = getattr(client, "with_options", None)
    if callable(with_options):
        try:
            return with_options(max_retries=max_retries)
        except Exception:
            raise ProviderConfigurationError(
                "The OpenAI client could not apply Agentrix's bounded retry policy."
            ) from None
    if max_retries:
        raise ProviderConfigurationError(
            "Injected OpenAI clients must support with_options for the retry bound."
        )
    return client


async def _create_chat_completion(
    client: object,
    request: ModelRequest,
    *,
    timeout: float,
    raw_response: bool = False,
    max_completion_tokens: bool = False,
    stream: bool | None = None,
) -> object:
    completions = cast(Any, client).chat.completions
    raw_create = getattr(
        getattr(completions, "with_raw_response", None), "create", None
    )
    create = raw_create if raw_response and callable(raw_create) else completions.create
    parameters = request.parameters
    kwargs: dict[str, object] = {
        "model": request.model,
        "messages": [_openai_message_payload(message) for message in request.messages],
        "timeout": timeout,
    }
    if stream is not None:
        kwargs["stream"] = stream
    if parameters.temperature is not None:
        kwargs["temperature"] = parameters.temperature
    if parameters.top_p is not None:
        kwargs["top_p"] = parameters.top_p
    if parameters.max_tokens is not None:
        kwargs["max_completion_tokens" if max_completion_tokens else "max_tokens"] = (
            parameters.max_tokens
        )
    if parameters.seed is not None:
        kwargs["seed"] = parameters.seed
    if parameters.stop is not None:
        kwargs["stop"] = list(parameters.stop)
    if request.tools:
        kwargs["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    "strict": True,
                },
            }
            for tool in request.tools
        ]
    if request.response_format is not None:
        response_format = request.response_format
        if response_format.type == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        else:
            assert (
                response_format.name is not None
                and response_format.json_schema is not None
            )
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_format.name,
                    "strict": response_format.strict,
                    "schema": response_format.json_schema,
                },
            }
    return await create(**kwargs)


def _openai_message_payload(message: object) -> dict[str, object]:
    typed = cast(Any, message)
    payload: dict[str, object] = {"role": typed.role, "content": typed.content}
    if typed.name is not None:
        payload["name"] = typed.name
    if typed.role == "tool":
        if not typed.tool_call_id:
            raise ProviderCapabilityError("tool results with a provider tool-call ID")
        payload["tool_call_id"] = typed.tool_call_id
    calls = typed.tool_calls
    if calls:
        serialized_calls: list[dict[str, object]] = []
        for call in calls:
            if call.call_id is None:
                raise ProviderCapabilityError("OpenAI tool-call history IDs")
            serialized_calls.append(
                {
                    "id": call.call_id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(
                            call.arguments,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ),
                    },
                }
            )
        payload["tool_calls"] = serialized_calls
    return payload


def _parse_openai_response(raw: object) -> ModelResponse:
    request_id: str | None = None
    try:
        request_id = _provider_identifier(getattr(raw, "_request_id", None))
        typed_response = cast(Any, raw)
        choices = getattr(typed_response, "choices", None)
        if not isinstance(choices, (list, tuple)) or len(choices) != 1:
            raise ValueError("Expected one completion choice.")
        message = choices[0].message
        finish_reason = _provider_identifier(getattr(choices[0], "finish_reason", None))
        content = getattr(message, "content", None)
        if content is not None and not isinstance(content, str):
            raise ValueError("Completion content must be a string.")
        text = content if isinstance(content, str) else ""
        tool_calls: list[ModelToolCall] = []
        for call in getattr(message, "tool_calls", None) or ():
            arguments = json.loads(call.function.arguments)
            if not isinstance(arguments, dict):
                raise ValueError("Tool call arguments must be a JSON object.")
            tool_calls.append(
                ModelToolCall(
                    call_id=call.id,
                    name=call.function.name,
                    arguments=arguments,
                )
            )
        refusal = getattr(message, "refusal", None)
        safety_blocked = isinstance(refusal, str) and bool(refusal.strip())
        if not text.strip() and not tool_calls and not safety_blocked:
            raise ValueError("Completion contained no content or tool calls.")
        usage_value = getattr(typed_response, "usage", None)
        usage = _parse_token_usage(
            usage_value,
            input_field="prompt_tokens",
            output_field="completion_tokens",
            total_field="total_tokens",
        )
        provider_metadata: dict[str, JsonValue] = {}
        for key in ("system_fingerprint", "service_tier"):
            value = getattr(typed_response, key, None)
            if type(value) in (str, int, float, bool) and not (
                isinstance(value, str) and len(value) > 256
            ):
                provider_metadata[key] = value
        return ModelResponse(
            content=(
                refusal
                if safety_blocked and not text and isinstance(refusal, str)
                else text
            ),
            tool_calls=tuple(tool_calls),
            usage=usage,
            provider_model_id=_provider_identifier(
                getattr(typed_response, "model", None)
            ),
            provider_request_id=request_id,
            finish_reason=finish_reason,
            safety_blocked=safety_blocked,
            provider_metadata=provider_metadata,
        )
    except Exception:
        raise MalformedModelResponseError(provider_request_id=request_id) from None


def _provider_identifier(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _parse_token_usage(
    usage: object | None,
    *,
    input_field: str,
    output_field: str,
    total_field: str,
) -> TokenUsage | None:
    if usage is None:
        return None
    typed_usage = cast(Any, usage)
    values = tuple(
        getattr(typed_usage, field, None)
        for field in (input_field, output_field, total_field)
    )
    if any(type(value) is not int or value < 0 for value in values):
        return None
    return TokenUsage(
        input_tokens=cast(int, values[0]),
        output_tokens=cast(int, values[1]),
        total_tokens=cast(int, values[2]),
    )


def _raise_provider_error(error: Exception) -> None:
    try:
        request_id = _provider_identifier(getattr(error, "request_id", None))
    except Exception:
        request_id = None

    status = _provider_status_code(error)
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.casefold():
        raise ProviderTimeoutError(provider_request_id=request_id) from None
    if status in (408, 504):
        raise ProviderTimeoutError(provider_request_id=request_id) from None
    if status in (401, 403):
        raise ProviderAuthenticationError(provider_request_id=request_id) from None
    if status == 404:
        raise ProviderModelNotFoundError() from None
    if status == 429:
        raise ProviderRateLimitError(provider_request_id=request_id) from None
    if status is not None and status >= 500:
        raise ProviderConnectionError() from None

    try:
        module = importlib.import_module("openai")
        typed_module = cast(Any, module)
    except ImportError:
        typed_module = None
    if typed_module is not None:
        for error_name, normalized_error in (
            ("AuthenticationError", ProviderAuthenticationError),
            ("APITimeoutError", ProviderTimeoutError),
            ("RateLimitError", ProviderRateLimitError),
        ):
            error_type = getattr(typed_module, error_name, None)
            if isinstance(error_type, type) and isinstance(error, error_type):
                if normalized_error is ProviderAuthenticationError:
                    raise ProviderAuthenticationError(
                        provider_request_id=request_id
                    ) from None
                if normalized_error is ProviderTimeoutError:
                    raise ProviderTimeoutError(provider_request_id=request_id) from None
                raise ProviderRateLimitError(provider_request_id=request_id) from None

    raise ModelProviderError(
        exception_type=type(error).__name__, provider_request_id=request_id
    ) from None


def _provider_status_code(error: Exception) -> int | None:
    for value in (
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        if type(value) is int and 100 <= value <= 599:
            return value
    return None
