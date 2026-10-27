"""Server-side provider registration and safe provider metadata."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentrix.managed.providers import ProviderCapabilities

if TYPE_CHECKING:
    from agentrix.managed.providers import ModelProvider


@dataclass(frozen=True, slots=True)
class StudioProviderBinding:
    """A trusted provider binding configured by the local server owner."""

    provider_id: str
    provider: ModelProvider
    model_ids: tuple[str, ...]
    capabilities: ProviderCapabilities = ProviderCapabilities()
    adapter: str = "registered"
    secret_configured: bool = False
    requires_live_opt_in: bool = True
    supports_seed: bool = False

    def __post_init__(self) -> None:
        _identifier(self.provider_id, "provider ID", 64)
        _identifier(self.adapter, "provider adapter", 64)
        if not isinstance(self.capabilities, ProviderCapabilities):
            raise ValueError("provider capabilities must use ProviderCapabilities")
        if type(self.secret_configured) is not bool:
            raise ValueError("secret_configured must be a boolean")
        if type(self.requires_live_opt_in) is not bool:
            raise ValueError("requires_live_opt_in must be a boolean")
        if type(self.supports_seed) is not bool:
            raise ValueError("supports_seed must be a boolean")
        if not isinstance(self.model_ids, tuple) or len(self.model_ids) > 64:
            raise ValueError("model_ids must be a tuple of at most 64 values")
        for model_id in self.model_ids:
            _identifier(model_id, "model ID", 256)
        if len(set(self.model_ids)) != len(self.model_ids):
            raise ValueError("model_ids must be unique")
        if not callable(getattr(self.provider, "generate", None)):
            raise ValueError("provider must expose an async generate method")


def default_provider_bindings() -> tuple[StudioProviderBinding, ...]:
    """Configure known adapters from environment presence without making calls."""
    bindings: list[StudioProviderBinding] = []
    openai_key = os.environ.get("OPENAI_API_KEY")
    openai_model = _safe_model_id(
        os.environ.get("AGENTRIX_OPENAI_MODEL"), (openai_key,)
    )
    if openai_key and openai_model is not None:
        from agentrix.managed.providers import OpenAIProvider

        bindings.append(
            StudioProviderBinding(
                provider_id="openai",
                provider=OpenAIProvider(),
                model_ids=(openai_model,),
                capabilities=ProviderCapabilities(tool_calls=True),
                adapter="openai-chat-completions",
                secret_configured=True,
                requires_live_opt_in=True,
                supports_seed=True,
            )
        )

    ollama_model = _safe_model_id(os.environ.get("AGENTRIX_OLLAMA_MODEL"), ())
    if ollama_model is not None:
        from agentrix.managed.ollama import OllamaProvider

        endpoint = os.environ.get("AGENTRIX_OLLAMA_ENDPOINT", "http://127.0.0.1:11434")
        try:
            provider = OllamaProvider(endpoint=endpoint, model=ollama_model)
        except ValueError:
            # A non-loopback endpoint is not registered by the local Studio.
            provider = None
        if provider is not None:
            bindings.append(
                StudioProviderBinding(
                    provider_id="ollama",
                    provider=provider,
                    model_ids=(ollama_model,),
                    capabilities=ProviderCapabilities(model_listing=True),
                    adapter="ollama-local",
                    secret_configured=False,
                    requires_live_opt_in=True,
                    supports_seed=True,
                )
            )
    return tuple(bindings)


def _safe_model_id(value: str | None, secrets: tuple[str | None, ...]) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
        or any(secret and (value == secret or secret in value) for secret in secrets)
    ):
        return None
    return value.strip()


def _identifier(value: str, field: str, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.encode("utf-8")) > limit
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} must be non-empty bounded text")
    return value
