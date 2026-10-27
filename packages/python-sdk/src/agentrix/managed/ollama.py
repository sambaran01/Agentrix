"""Optional, bounded one-shot chat against an existing loopback Ollama server."""

import asyncio
import importlib
import ipaddress
import json
import math
from typing import Any, cast
from urllib.parse import urlsplit

from agentrix.managed.errors import (
    MalformedModelResponseError,
    ManagedCallError,
    ModelProviderError,
    OptionalProviderDependencyError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    MAX_MANAGED_PAYLOAD_BYTES,
    ModelRequest,
    ModelResponse,
    TokenUsage,
)
from agentrix.managed.providers import (
    ProviderCapabilities,
    _provider_identifier,
    require_provider_capabilities,
)


def _httpx() -> Any:
    try:
        return importlib.import_module("httpx")
    except ImportError:
        raise OptionalProviderDependencyError(provider="ollama") from None


class OllamaProvider:
    """Text chat only; never installs models or falls back to another endpoint.

    A supplied AsyncClient stays owned by its caller. Its transports must have
    retries disabled; Agentrix bounds retries itself. The default transport does
    not retry, follow redirects, or use environment proxy settings.
    """

    capabilities = ProviderCapabilities(
        model_listing=True,
        system_instructions=True,
        multi_turn=True,
        supports_seed=True,
    )

    def __init__(
        self,
        *,
        endpoint: str = "http://127.0.0.1:11434",
        model: str | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        client: object | None = None,
    ) -> None:
        try:
            parsed = urlsplit(endpoint)
            host = parsed.hostname
            local = host == "localhost" or (
                host is not None and ipaddress.ip_address(host).is_loopback
            )
            valid = (
                parsed.scheme in ("http", "https")
                and local
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
                and parsed.path in ("", "/")
            )
            _ = parsed.port
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError("endpoint must be a credential-free loopback HTTP URL.")
        if model is not None and _provider_identifier(model) is None:
            raise ValueError("model must be a non-empty bounded identifier.")
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive and finite.")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 through 5.")
        self._endpoint = endpoint.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._client = client

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        require_provider_capabilities(self, request)
        if request.tools or any(
            message.role not in ("system", "user", "assistant")
            or message.name is not None
            or message.tool_call_id is not None
            or message.tool_calls
            for message in request.messages
        ):
            raise ProviderConfigurationError(
                "This Ollama adapter supports text chat without tool calls only."
            )
        if self._model is not None and request.model != self._model:
            raise ProviderConfigurationError(
                "The requested model differs from the configured Ollama model."
            )
        parameters = request.parameters.model_dump(exclude_none=True)
        if "max_tokens" in parameters:
            parameters["num_predict"] = parameters.pop("max_tokens")
        raw = await self._request(
            "POST",
            "/api/chat",
            {
                "model": request.model,
                "messages": [
                    {"role": message.role, "content": message.content}
                    for message in request.messages
                ],
                "stream": False,
                "options": parameters,
            },
        )
        return _parse_chat(raw)

    async def list_models(self) -> tuple[str, ...]:
        """Read /api/tags only; no pull/create/generate request is made."""
        raw = await self._request("GET", "/api/tags")
        try:
            models = raw["models"]
            if not isinstance(models, list):
                raise ValueError
            names: list[str] = []
            for item in models:
                name = _provider_identifier(item.get("name"))
                if name is None:
                    raise ValueError
                names.append(name)
            return tuple(names)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise MalformedModelResponseError() from None

    async def health_check(self, *, model: str | None = None) -> tuple[str, ...]:
        """Return installed models, rejecting an absent configured/requested model."""
        names = await self.list_models()
        selected = model if model is not None else self._model
        if selected is not None and selected not in names:
            raise ProviderModelNotFoundError()
        return names

    async def _request(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> dict[str, Any]:
        httpx = _httpx()
        for attempt in range(self._max_retries + 1):
            try:
                async with asyncio.timeout(self._timeout):
                    if self._client is None:
                        async with httpx.AsyncClient(trust_env=False) as client:
                            return await self._read(client, method, path, payload)
                    return await self._read(self._client, method, path, payload)
            except asyncio.CancelledError:
                raise
            except (TimeoutError, httpx.TimeoutException):
                error: ManagedCallError = ProviderTimeoutError()
            except httpx.TransportError:
                error = ProviderConnectionError()
            except (ProviderRateLimitError, ProviderConnectionError) as caught:
                error = caught
            except ManagedCallError:
                raise
            except Exception:
                raise ModelProviderError() from None
            if attempt == self._max_retries:
                raise error from None
        raise AssertionError("Bounded retry loop must return or raise.")

    async def _read(
        self, client: object, method: str, path: str, payload: dict[str, object] | None
    ) -> dict[str, Any]:
        async with cast(Any, client).stream(
            method,
            self._endpoint + path,
            json=payload,
            timeout=self._timeout,
            follow_redirects=False,
        ) as response:
            if response.status_code == 404 and path == "/api/chat":
                raise ProviderModelNotFoundError()
            if response.status_code == 429:
                raise ProviderRateLimitError()
            if response.status_code >= 500:
                raise ProviderConnectionError()
            if response.status_code != 200:
                raise ModelProviderError()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_MANAGED_PAYLOAD_BYTES:
                    raise MalformedModelResponseError()
                data.extend(chunk)
            try:
                raw = json.loads(data)
                if not isinstance(raw, dict):
                    raise ValueError
                return raw
            except (ValueError, UnicodeError, RecursionError):
                raise MalformedModelResponseError() from None


def _parse_chat(raw: dict[str, Any]) -> ModelResponse:
    try:
        message = raw["message"]
        model = _provider_identifier(raw.get("model"))
        if (
            raw.get("done") is not True
            or model is None
            or message.get("role") != "assistant"
            or not isinstance(message.get("content"), str)
            or not message["content"].strip()
            or message.get("tool_calls")
            or "error" in raw
        ):
            raise ValueError
        counts = [raw.get("prompt_eval_count"), raw.get("eval_count")]
        if any(
            value is not None and (type(value) is not int or value < 0)
            for value in counts
        ):
            raise ValueError
        usage = None
        if counts[0] is not None and counts[1] is not None:
            usage = TokenUsage(
                input_tokens=counts[0],
                output_tokens=counts[1],
                total_tokens=counts[0] + counts[1],
            )
        return ModelResponse(
            content=message["content"],
            usage=usage,
            provider_model_id=model,
            finish_reason=_provider_identifier(raw.get("done_reason")),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise MalformedModelResponseError() from None
