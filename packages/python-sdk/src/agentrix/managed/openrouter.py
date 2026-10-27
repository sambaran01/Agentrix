"""Optional OpenRouter adapter over the OpenAI-compatible chat API."""

from __future__ import annotations

import asyncio
import importlib
import math
import os
from collections.abc import Callable, Mapping
from typing import Any, cast

from agentrix.managed.errors import (
    ManagedCallError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderEndpointProbeError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    endpoint_reachability_from_error,
)
from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.managed.providers import (
    ProviderCapabilities,
    _create_chat_completion,
    _effective_model_capabilities,
    _freeze_model_capabilities,
    _parse_openai_response,
    require_provider_capabilities,
)

_OPENROUTER_API_BASE_URL = "https://openrouter.ai/api/v1"


def _import_openai_module() -> object:
    try:
        return importlib.import_module("openai")
    except ImportError:
        raise OptionalProviderDependencyError(provider="openai") from None


def _import_openai_async_client() -> object:
    try:
        module = _import_openai_module()
    except OptionalProviderDependencyError:
        raise OptionalProviderDependencyError(provider="openrouter") from None
    except ImportError:
        raise OptionalProviderDependencyError(provider="openrouter") from None
    try:
        return cast(Any, module).AsyncOpenAI
    except Exception:
        raise ProviderConfigurationError(
            "The installed OpenAI SDK does not expose its async client."
        ) from None


class OpenRouterProvider:
    """OpenRouter chat completions using only OpenRouter credentials.

    The endpoint is pinned to OpenRouter's official API host. OpenAI-compatible
    request/response conversion is shared with Agentrix's existing adapter, but
    model-specific capabilities remain conditional because OpenRouter routes to
    upstream models with different feature support.
    """

    capabilities = ProviderCapabilities(
        endpoint_check=True,
        system_instructions=True,
        multi_turn=True,
        conditional_capabilities=("tool_calls", "structured_outputs", "seed"),
    )

    def __init__(
        self,
        *,
        api_key_env: str = "OPENROUTER_API_KEY",
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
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
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ValueError("api_key_env must name an environment variable.")
        self._api_key_env = api_key_env
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = max_retries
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
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to use "
                    "the OpenRouter provider."
                )
            try:
                factory = cast(Callable[..., object], _import_openai_async_client())
            except ImportError:
                raise OptionalProviderDependencyError(provider="openrouter") from None
            try:
                client = factory(
                    api_key=api_key,
                    base_url=_OPENROUTER_API_BASE_URL,
                    timeout=self._timeout_seconds,
                    max_retries=self._max_retries,
                )
            except Exception:
                raise ProviderConfigurationError(
                    "The OpenRouter client could not be configured."
                ) from None
            self._client = client

        try:
            configured_client = _client_with_retry_policy(
                client,
                max_retries=self._max_retries,
                timeout=self._timeout_seconds,
            )
            raw = await _create_chat_completion(
                configured_client, request, timeout=self._timeout_seconds
            )
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            _raise_openrouter_error(error)
        return _parse_openai_response(raw)

    async def check_endpoint(self) -> None:
        """Make one bounded, non-generative request to OpenRouter's catalog."""
        client = self._client
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if api_key is None or not api_key.strip():
                raise ProviderConfigurationError(
                    f"Set the {self._api_key_env} environment variable to check "
                    "the OpenRouter endpoint."
                )
            try:
                factory = cast(Callable[..., object], _import_openai_async_client())
                client = factory(
                    api_key=api_key,
                    base_url=_OPENROUTER_API_BASE_URL,
                    timeout=self._timeout_seconds,
                    max_retries=0,
                )
            except ManagedCallError:
                raise
            except Exception:
                raise ProviderConfigurationError(
                    "The OpenRouter client could not be configured."
                ) from None
            self._client = client

        try:
            configured_client = _client_with_retry_policy(
                client,
                max_retries=0,
                timeout=self._timeout_seconds,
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


def _client_with_retry_policy(
    client: object, *, max_retries: int, timeout: float
) -> object:
    with_options = getattr(client, "with_options", None)
    if callable(with_options):
        try:
            return with_options(max_retries=max_retries, timeout=timeout)
        except Exception:
            raise ProviderConfigurationError(
                "The OpenRouter client could not apply the bounded request policy."
            ) from None
    if max_retries:
        raise ProviderConfigurationError(
            "Injected OpenRouter clients must support with_options for the retry bound."
        )
    return client


def _safe_identifier(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _raise_openrouter_error(error: Exception) -> None:
    request_id = _safe_identifier(
        getattr(error, "request_id", None) or getattr(error, "_request_id", None)
    )
    try:
        module = cast(Any, _import_openai_module())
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
