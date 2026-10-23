"""Provider contracts, deterministic fake provider, and optional OpenAI adapter."""

import asyncio
import importlib
import json
import math
import os
from collections.abc import Callable, Mapping
from typing import Any, Protocol, cast

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderConfigurationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    TokenUsage,
)


class ModelProvider(Protocol):
    async def generate(self, request: ModelRequest, /) -> ModelResponse: ...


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
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if not api_key:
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
                timeout=self._timeout_seconds,
                max_retries=self._max_retries,
            )
            self._client = client

        try:
            raw = await _create_chat_completion(
                client, request, timeout=self._timeout_seconds
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _raise_provider_error(error)
        return _parse_openai_response(raw)


async def _create_chat_completion(
    client: object, request: ModelRequest, *, timeout: float
) -> object:
    create = cast(Any, client).chat.completions.create
    parameters = request.parameters
    kwargs: dict[str, object] = {
        "model": request.model,
        "messages": [
            message.model_dump(exclude_none=True) for message in request.messages
        ],
        "timeout": timeout,
    }
    if parameters.temperature is not None:
        kwargs["temperature"] = parameters.temperature
    if parameters.top_p is not None:
        kwargs["top_p"] = parameters.top_p
    if parameters.max_tokens is not None:
        kwargs["max_tokens"] = parameters.max_tokens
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
    return await create(**kwargs)


def _parse_openai_response(raw: object) -> ModelResponse:
    try:
        typed_response = cast(Any, raw)
        choices = typed_response.choices
        if not choices:
            return ModelResponse(content="", provider_request_id=_request_id(raw))
        message = choices[0].message
        text = getattr(message, "content", None) or ""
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
        usage_value = typed_response.usage
        usage = (
            None
            if usage_value is None
            else TokenUsage(
                input_tokens=usage_value.prompt_tokens,
                output_tokens=usage_value.completion_tokens,
                total_tokens=usage_value.total_tokens,
            )
        )
        return ModelResponse(
            content=text,
            tool_calls=tuple(tool_calls),
            usage=usage,
            provider_request_id=_request_id(raw),
        )
    except Exception:
        raise MalformedModelResponseError() from None


def _request_id(raw: object) -> str | None:
    value = getattr(raw, "_request_id", None)
    return value if isinstance(value, str) else None


def _raise_provider_error(error: Exception) -> None:
    try:
        module = importlib.import_module("openai")
        typed_module = cast(Any, module)
        if isinstance(error, typed_module.APITimeoutError):
            raise ProviderTimeoutError() from None
        if isinstance(error, typed_module.RateLimitError):
            raise ProviderRateLimitError() from None
    except ImportError:
        pass
    raise ModelProviderError(exception_type=type(error).__name__) from None
