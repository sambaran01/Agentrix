"""Optional Anthropic Messages API adapter for managed model calls."""

from __future__ import annotations

import asyncio
import importlib
import math
import os
from collections.abc import Callable, Mapping
from typing import Any, cast

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ManagedCallError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderEndpointProbeError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    endpoint_reachability_from_error,
)
from agentrix.managed.models import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    TokenUsage,
)
from agentrix.managed.providers import (
    ProviderCapabilities,
    _effective_model_capabilities,
    _freeze_model_capabilities,
    require_provider_capabilities,
)

_ANTHROPIC_API_BASE_URL = "https://api.anthropic.com"
_DEFAULT_MAX_TOKENS = 1024


def _import_anthropic_module() -> object:
    try:
        return importlib.import_module("anthropic")
    except ImportError:
        raise OptionalProviderDependencyError(provider="anthropic") from None


def _import_anthropic_async_client() -> object:
    try:
        return cast(Any, _import_anthropic_module()).AsyncAnthropic
    except OptionalProviderDependencyError:
        raise
    except Exception:
        raise ProviderConfigurationError(
            "The installed Anthropic SDK does not expose its async client."
        ) from None


class AnthropicProvider:
    """Adapt Anthropic's Messages API to Agentrix's managed model contract.

    SDK imports are lazy and the API host is fixed so ambient SDK base-URL
    configuration cannot redirect credentials to another endpoint.
    """

    capabilities = ProviderCapabilities(
        endpoint_check=True,
        system_instructions=True,
        multi_turn=True,
        conditional_capabilities=("tool_calls", "structured_outputs"),
    )

    def __init__(
        self,
        *,
        api_key_env: str = "ANTHROPIC_API_KEY",
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        default_max_tokens: int = _DEFAULT_MAX_TOKENS,
        model_capabilities: Mapping[str, tuple[str, ...]] | None = None,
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
        if type(default_max_tokens) is not int or default_max_tokens <= 0:
            raise ValueError("default_max_tokens must be a positive integer.")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ValueError("api_key_env must name an environment variable.")
        self._api_key_env = api_key_env
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = max_retries
        self._default_max_tokens = default_max_tokens
        self._model_capabilities = _freeze_model_capabilities(
            model_capabilities,
            conditional_capabilities=self.capabilities.conditional_capabilities,
        )
        self._client = client

    def capabilities_for_model(self, model_id: str) -> ProviderCapabilities | None:
        """Return explicitly configured feature support for the exact model ID."""
        features = self._model_capabilities.get(model_id)
        if features is None:
            return None
        return _effective_model_capabilities(self.capabilities, features)

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        require_provider_capabilities(self, request)
        _validate_anthropic_request(request)
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to use "
                    "the Anthropic provider."
                )
            try:
                factory = cast(Callable[..., object], _import_anthropic_async_client())
            except ImportError:
                raise OptionalProviderDependencyError(provider="anthropic") from None
            try:
                client = factory(
                    api_key=api_key,
                    base_url=_ANTHROPIC_API_BASE_URL,
                    timeout=self._timeout_seconds,
                    max_retries=self._max_retries,
                )
            except Exception:
                raise ProviderConfigurationError(
                    "The Anthropic client could not be configured."
                ) from None
            self._client = client

        try:
            configured_client = _client_with_retry_policy(
                client,
                max_retries=self._max_retries,
                timeout=self._timeout_seconds,
            )
            raw = await cast(Any, configured_client).messages.create(
                **_anthropic_request_payload(
                    request,
                    default_max_tokens=self._default_max_tokens,
                    timeout=self._timeout_seconds,
                )
            )
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            _raise_anthropic_error(error)
        return _parse_anthropic_response(raw)

    async def check_endpoint(self) -> None:
        """Make one bounded, non-generative model-catalog request."""
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to check "
                    "the Anthropic endpoint."
                )
            try:
                factory = cast(Callable[..., object], _import_anthropic_async_client())
                client = factory(
                    api_key=api_key,
                    base_url=_ANTHROPIC_API_BASE_URL,
                    timeout=self._timeout_seconds,
                    max_retries=0,
                )
            except ManagedCallError:
                raise
            except Exception:
                raise ProviderConfigurationError(
                    "The Anthropic client could not be configured."
                ) from None
            self._client = client

        try:
            configured_client = _client_with_retry_policy(
                client,
                max_retries=0,
                timeout=self._timeout_seconds,
            )
            async with asyncio.timeout(self._timeout_seconds):
                await cast(Any, configured_client).models.list(limit=1)
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            raise ProviderEndpointProbeError(
                endpoint_reachability_from_error(error)
            ) from None


def _client_with_retry_policy(
    client: object, *, max_retries: int, timeout: float
) -> object:
    with_options = getattr(client, "with_options", None)
    if callable(with_options):
        try:
            return with_options(max_retries=max_retries, timeout=timeout)
        except Exception:
            raise ProviderConfigurationError(
                "The Anthropic client could not apply the bounded request policy."
            ) from None
    if max_retries:
        raise ProviderConfigurationError(
            "Injected Anthropic clients must support with_options for the retry bound."
        )
    return client


def _validate_anthropic_request(request: ModelRequest) -> None:
    if request.parameters.seed is not None:
        raise ProviderCapabilityError("seeded generation")
    if (
        request.parameters.temperature is not None
        or request.parameters.top_p is not None
    ):
        raise ProviderCapabilityError(
            "temperature/top_p sampling parameters removed from the Anthropic "
            "Messages API"
        )
    for message in request.messages:
        if message.role == "assistant":
            for call in message.tool_calls:
                if call.call_id is None:
                    raise ProviderCapabilityError(
                        "Anthropic assistant tool-call history IDs"
                    )
        if message.role == "tool" and not message.tool_call_id:
            raise ProviderCapabilityError("Anthropic tool results with a tool-use ID")


def _anthropic_request_payload(
    request: ModelRequest, *, default_max_tokens: int, timeout: float
) -> dict[str, object]:
    parameters = request.parameters
    system_messages = [
        message.content
        for message in request.messages
        if message.role in ("system", "developer")
    ]
    kwargs: dict[str, object] = {
        "model": request.model,
        "max_tokens": parameters.max_tokens or default_max_tokens,
        "messages": _anthropic_messages(request.messages),
        "timeout": timeout,
    }
    if system_messages:
        kwargs["system"] = "\n\n".join(system_messages)
    if parameters.stop is not None:
        kwargs["stop_sequences"] = list(parameters.stop)
    if request.tools:
        kwargs["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters,
            }
            for tool in request.tools
        ]
    if request.response_format is not None:
        spec = request.response_format
        if spec.type == "json_object":
            schema: object = {"type": "object"}
        else:
            assert spec.json_schema is not None
            schema = spec.json_schema
        # Anthropic's current Messages API accepts JSON Schema through
        # output_config.format. A bare object request uses the equivalent
        # minimal object schema; model support is conditional upstream.
        kwargs["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    return kwargs


def _anthropic_messages(messages: tuple[ModelMessage, ...]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for message in messages:
        if message.role in ("system", "developer"):
            continue
        if message.role == "tool":
            content: str | list[dict[str, object]] = [
                {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id,
                    "content": message.content,
                }
            ]
            role = "user"
        else:
            role = message.role
            blocks: list[dict[str, object]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            if message.role == "assistant":
                for call in message.tool_calls:
                    # IDs are validated before credentials or network access.
                    assert call.call_id is not None
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.call_id,
                            "name": call.name,
                            "input": call.arguments,
                        }
                    )
            content = (
                cast(str, blocks[0]["text"])
                if len(blocks) == 1 and blocks[0].get("type") == "text"
                else blocks
            )
        if result and result[-1]["role"] == role:
            result[-1]["content"] = _as_anthropic_blocks(
                result[-1]["content"]
            ) + _as_anthropic_blocks(content)
        else:
            result.append({"role": role, "content": content})
    return result


def _as_anthropic_blocks(content: object) -> list[dict[str, object]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list) and all(isinstance(block, dict) for block in content):
        return cast(list[dict[str, object]], content)
    raise ProviderConfigurationError("The Anthropic message content is unsupported.")


def _parse_anthropic_response(raw: object) -> ModelResponse:
    request_id = _safe_identifier(
        getattr(raw, "_request_id", None) or getattr(raw, "request_id", None)
    )
    try:
        content_blocks = getattr(raw, "content", None)
        if not isinstance(content_blocks, (list, tuple)):
            raise ValueError("Content blocks must be a sequence.")
        text_parts: list[str] = []
        tool_calls: list[ModelToolCall] = []
        for block in content_blocks:
            kind = getattr(block, "type", None)
            if kind == "text":
                text = getattr(block, "text", None)
                if not isinstance(text, str):
                    raise ValueError("Text block must contain text.")
                text_parts.append(text)
            elif kind == "tool_use":
                arguments = getattr(block, "input", None)
                if not isinstance(arguments, dict):
                    raise ValueError("Tool input must be a JSON object.")
                call_id = _safe_identifier(getattr(block, "id", None))
                name = _safe_identifier(getattr(block, "name", None))
                if call_id is None or name is None:
                    raise ValueError("Tool use block omitted its provider ID or name.")
                tool_calls.append(
                    ModelToolCall(
                        call_id=call_id,
                        name=name,
                        arguments=arguments,
                    )
                )
            elif kind == "refusal":
                text = getattr(block, "text", None)
                if isinstance(text, str):
                    text_parts.append(text)
        finish_reason = _safe_identifier(getattr(raw, "stop_reason", None))
        safety_blocked = finish_reason == "refusal" or any(
            getattr(block, "type", None) == "refusal" for block in content_blocks
        )
        text = "".join(text_parts)
        if not text.strip() and not tool_calls and not safety_blocked:
            raise ValueError("Response contained no text or tool calls.")
        usage = _anthropic_usage(getattr(raw, "usage", None))
        return ModelResponse(
            content=text,
            tool_calls=tuple(tool_calls),
            usage=usage,
            provider_model_id=_safe_identifier(getattr(raw, "model", None)),
            provider_request_id=request_id,
            finish_reason=finish_reason,
            safety_blocked=safety_blocked,
            provider_metadata={},
        )
    except Exception:
        raise MalformedModelResponseError(provider_request_id=request_id) from None


def _anthropic_usage(usage: object | None) -> TokenUsage | None:
    if usage is None:
        return None
    input_tokens = getattr(usage, "input_tokens", None)
    output_tokens = getattr(usage, "output_tokens", None)
    if (
        type(input_tokens) is not int
        or input_tokens < 0
        or type(output_tokens) is not int
        or output_tokens < 0
    ):
        return None
    # Anthropic reports input and output separately; total is their exact sum.
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )


def _safe_identifier(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _raise_anthropic_error(error: Exception) -> None:
    request_id = _safe_identifier(
        getattr(error, "request_id", None) or getattr(error, "_request_id", None)
    )
    try:
        module = cast(Any, _import_anthropic_module())
    except OptionalProviderDependencyError:
        module = None
    if module is not None:
        for name in ("AuthenticationError", "APITimeoutError", "RateLimitError"):
            error_type = getattr(module, name, None)
            if isinstance(error_type, type) and isinstance(error, error_type):
                if name == "AuthenticationError":
                    raise ProviderAuthenticationError(
                        provider_request_id=request_id
                    ) from None
                if name == "APITimeoutError":
                    raise ProviderTimeoutError(provider_request_id=request_id) from None
                raise ProviderRateLimitError(provider_request_id=request_id) from None
        for name in ("APIConnectionError", "NotFoundError"):
            error_type = getattr(module, name, None)
            if isinstance(error_type, type) and isinstance(error, error_type):
                if name == "APIConnectionError":
                    raise ProviderConnectionError() from None
                raise ProviderModelNotFoundError() from None
    status_code = _provider_status_code(error)
    if status_code in (408, 504):
        raise ProviderTimeoutError(provider_request_id=request_id) from None
    if status_code in (401, 403):
        raise ProviderAuthenticationError(provider_request_id=request_id) from None
    if status_code == 429:
        raise ProviderRateLimitError(provider_request_id=request_id) from None
    if status_code == 404:
        raise ProviderModelNotFoundError() from None
    if status_code is not None and status_code >= 500:
        raise ProviderConnectionError() from None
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
