"""Server-side provider registration and safe provider metadata."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, TypedDict
from urllib.parse import urlsplit

from agentrix.managed.providers import ProviderCapabilities, provider_capabilities

if TYPE_CHECKING:
    from agentrix.managed.providers import ModelProvider


class _EmbeddingMetadata(TypedDict, total=False):
    embedding_profile: str
    embedding_model_id: str
    embedding_dimensions: int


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
    embedding_profile: str | None = None
    embedding_model_id: str | None = None
    embedding_dimensions: int | None = None
    aws_region: str | None = None
    credentials_configured: bool | None = None
    inference_profile_configured: bool | None = None
    invocation_apis: (
        tuple[Literal["converse", "converse_stream", "invoke_model"], ...] | None
    ) = None
    streaming: bool | None = None
    converse: bool | None = None
    converse_stream: bool | None = None
    invoke_model: bool | None = None
    auth_mode: Literal["legacy", "api_key", "iam", "aws_profile"] | None = None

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
        if self.embedding_profile is not None:
            _identifier(self.embedding_profile, "embedding profile", 256)
        if self.embedding_model_id is not None:
            _identifier(self.embedding_model_id, "embedding model ID", 256)
        if self.embedding_dimensions is not None and (
            type(self.embedding_dimensions) is not int
            or not 1 <= self.embedding_dimensions <= 65_536
        ):
            raise ValueError("embedding dimensions are outside supported bounds")
        if self.aws_region is not None:
            _identifier(self.aws_region, "AWS region", 64)
        if self.auth_mode not in (None, "legacy", "api_key", "iam", "aws_profile"):
            raise ValueError(
                "auth_mode must be a supported Bedrock authentication mode"
            )
        for name in (
            "credentials_configured",
            "inference_profile_configured",
            "streaming",
            "converse",
            "converse_stream",
            "invoke_model",
        ):
            value = getattr(self, name)
            if value is not None and type(value) is not bool:
                raise ValueError(f"{name} must be a boolean or None")
        if self.invocation_apis is not None and (
            not isinstance(self.invocation_apis, tuple)
            or len(self.invocation_apis) > 3
            or len(set(self.invocation_apis)) != len(self.invocation_apis)
            or any(
                api not in {"converse", "converse_stream", "invoke_model"}
                for api in self.invocation_apis
            )
        ):
            raise ValueError("invocation_apis must contain unique known Bedrock APIs")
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
    if openai_model is not None:
        from agentrix.managed.providers import OpenAIProvider

        bindings.append(
            StudioProviderBinding(
                provider_id="openai",
                provider=OpenAIProvider(),
                model_ids=(openai_model,),
                capabilities=ProviderCapabilities(
                    tool_calls=True,
                    endpoint_check=True,
                    system_instructions=True,
                    multi_turn=True,
                    structured_outputs=True,
                    embeddings=True,
                    supports_seed=True,
                ),
                adapter="openai-chat-completions",
                secret_configured=_configured_secret(openai_key),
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
                    capabilities=ProviderCapabilities(
                        model_listing=True,
                        system_instructions=True,
                        multi_turn=True,
                        embeddings=True,
                        supports_seed=True,
                    ),
                    adapter="ollama-local",
                    secret_configured=False,
                    requires_live_opt_in=True,
                    supports_seed=True,
                )
            )

    gemini_key = os.environ.get("GEMINI_API_KEY")
    gemini_model = _safe_model_id(
        os.environ.get("AGENTRIX_GEMINI_MODEL"), (gemini_key,)
    )
    if gemini_model is not None:
        from agentrix.managed.gemini import GeminiProvider

        embedding = _configured_embedding_metadata("gemini")
        bindings.append(
            StudioProviderBinding(
                provider_id="gemini",
                provider=GeminiProvider(),
                model_ids=(gemini_model,),
                capabilities=ProviderCapabilities(
                    tool_calls=True,
                    endpoint_check=True,
                    system_instructions=True,
                    multi_turn=True,
                    structured_outputs=True,
                    embeddings=True,
                    supports_seed=True,
                ),
                adapter="google-gemini",
                secret_configured=_configured_secret(gemini_key),
                supports_seed=True,
                **embedding,
            )
        )

    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    anthropic_model = _safe_model_id(
        os.environ.get("AGENTRIX_ANTHROPIC_MODEL"), (anthropic_key,)
    )
    if anthropic_model is not None:
        from agentrix.managed.anthropic import AnthropicProvider

        model_capabilities = _configured_model_capabilities(
            "AGENTRIX_ANTHROPIC_MODEL_CAPABILITIES",
            anthropic_model,
            AnthropicProvider.capabilities.conditional_capabilities,
        )
        anthropic_provider = AnthropicProvider(model_capabilities=model_capabilities)
        capabilities = (
            provider_capabilities(anthropic_provider, anthropic_model)
            if model_capabilities
            else AnthropicProvider.capabilities
        )
        bindings.append(
            StudioProviderBinding(
                provider_id="anthropic",
                provider=anthropic_provider,
                model_ids=(anthropic_model,),
                capabilities=capabilities,
                adapter="anthropic-messages",
                secret_configured=_configured_secret(anthropic_key),
                supports_seed=False,
            )
        )

    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    openrouter_model = _safe_model_id(
        os.environ.get("AGENTRIX_OPENROUTER_MODEL"), (openrouter_key,)
    )
    if openrouter_model is not None:
        from agentrix.managed.openrouter import OpenRouterProvider

        model_capabilities = _configured_model_capabilities(
            "AGENTRIX_OPENROUTER_MODEL_CAPABILITIES",
            openrouter_model,
            OpenRouterProvider.capabilities.conditional_capabilities,
        )
        openrouter_provider = OpenRouterProvider(model_capabilities=model_capabilities)
        capabilities = (
            provider_capabilities(openrouter_provider, openrouter_model)
            if model_capabilities
            else OpenRouterProvider.capabilities
        )
        bindings.append(
            StudioProviderBinding(
                provider_id="openrouter",
                provider=openrouter_provider,
                model_ids=(openrouter_model,),
                capabilities=capabilities,
                adapter="openrouter-chat-completions",
                secret_configured=_configured_secret(openrouter_key),
                supports_seed=capabilities.supports_seed,
            )
        )

    groq_key = os.environ.get("GROQ_API_KEY")
    groq_model = _safe_model_id(os.environ.get("AGENTRIX_GROQ_MODEL"), (groq_key,))
    if groq_model is not None:
        from agentrix.managed.groq import GroqProvider

        model_capabilities = _configured_model_capabilities(
            "AGENTRIX_GROQ_MODEL_CAPABILITIES",
            groq_model,
            GroqProvider.capabilities.conditional_capabilities,
        )
        groq_provider = GroqProvider(model_capabilities=model_capabilities)
        capabilities = (
            provider_capabilities(groq_provider, groq_model)
            if model_capabilities
            else GroqProvider.capabilities
        )
        bindings.append(
            StudioProviderBinding(
                provider_id="groq",
                provider=groq_provider,
                model_ids=(groq_model,),
                capabilities=capabilities,
                adapter="groq-chat-completions",
                secret_configured=_configured_secret(groq_key),
                supports_seed=capabilities.supports_seed,
            )
        )

    bedrock_binding = default_bedrock_provider_binding()
    if bedrock_binding.model_ids:
        bindings.append(bedrock_binding)
    local_fixture_binding = _local_fixture_provider_binding()
    if local_fixture_binding is not None:
        bindings.append(local_fixture_binding)
    return tuple(bindings)


def _local_fixture_provider_binding() -> StudioProviderBinding | None:
    names = (
        "AGENTRIX_TEST_PROVIDER_BASE_URL",
        "AGENTRIX_TEST_PROVIDER_KEY",
        "AGENTRIX_TEST_MODEL_ID",
    )
    values = tuple(os.environ.get(name) for name in names)
    if not any(values):
        return None
    if any(not value for value in values):
        raise ValueError(
            "loopback test provider URL, key, and model must be configured together"
        )
    endpoint, api_key, model_id = values
    if endpoint is None or api_key is None or model_id is None:
        raise ValueError("loopback test provider configuration is incomplete")
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        port = parsed.port
        is_loopback_ip = host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback_ip = False
        parsed = urlsplit("")
        port = None
    if (
        not is_loopback_ip
        or parsed.scheme != "http"
        or port is None
        or parsed.path != "/v1"
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("loopback test provider URL must be a loopback /v1 endpoint")
    if (
        not api_key.strip()
        or len(api_key) > 4096
        or not model_id.strip()
        or len(model_id) > 256
        or any(ord(character) < 32 for character in model_id)
        or api_key in model_id
    ):
        raise ValueError("loopback test provider key or model is invalid")
    try:
        from openai import AsyncOpenAI

        from agentrix.managed.providers import OpenAIProvider
    except ImportError:
        raise ValueError(
            "loopback test provider requires the optional OpenAI client"
        ) from None
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=endpoint,
        timeout=30.0,
        max_retries=0,
    )
    provider = OpenAIProvider(
        api_key_env=names[1],
        timeout_seconds=30.0,
        max_retries=0,
        client=client,
    )
    return StudioProviderBinding(
        provider_id="local-fixture",
        provider=provider,
        model_ids=(model_id,),
        capabilities=OpenAIProvider.capabilities,
        adapter="openai-compatible-loopback",
        secret_configured=True,
        requires_live_opt_in=True,
        supports_seed=True,
    )


def default_bedrock_provider_binding() -> StudioProviderBinding:
    """Return safe Bedrock metadata; callers register it only with a model ID."""
    from agentrix.managed.bedrock import BedrockProvider

    bedrock_model = _safe_model_id(
        os.environ.get("AGENTRIX_BEDROCK_MODEL"), _bedrock_credential_env_values()
    )
    configured_region = _safe_model_id(
        os.environ.get("AGENTRIX_BEDROCK_REGION")
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION"),
        (),
    )
    bedrock_profile = _safe_model_id(os.environ.get("AGENTRIX_BEDROCK_PROFILE"), ())
    bedrock_provider = BedrockProvider(
        region_name=configured_region,
        profile_name=bedrock_profile,
    )
    bedrock_region = bedrock_provider.region_name
    model_ids = () if bedrock_model is None else (bedrock_model,)
    capabilities = (
        bedrock_provider.capabilities
        if bedrock_model is None
        else bedrock_provider.capabilities_for_model(bedrock_model)
    )
    capabilities = replace(capabilities, embeddings=True)
    embedding_metadata = _configured_embedding_metadata("bedrock")
    invocation_apis: (
        tuple[Literal["converse", "converse_stream", "invoke_model"], ...] | None
    ) = None
    streaming: bool | None = None
    converse: bool | None = None
    converse_stream: bool | None = None
    invoke_model: bool | None = None
    inference_profile_configured: bool | None = None
    if bedrock_model is not None:
        api = bedrock_provider.api_for_model(bedrock_model)
        streaming_api = bedrock_provider.api_for_model(bedrock_model, streaming=True)
        invocation_apis = tuple(
            selected_api
            for selected_api in (api, streaming_api)
            if selected_api is not None
        )
        streaming = capabilities.streaming
        converse = api == "converse"
        converse_stream = streaming_api == "converse_stream"
        invoke_model = api == "invoke_model"
        inference_profile_configured = bedrock_provider.is_inference_profile(
            bedrock_model
        )
    return StudioProviderBinding(
        provider_id="bedrock",
        provider=bedrock_provider,
        model_ids=model_ids,
        capabilities=capabilities,
        adapter="aws-bedrock-runtime",
        secret_configured=False,
        requires_live_opt_in=True,
        supports_seed=capabilities.supports_seed,
        aws_region=bedrock_region,
        auth_mode=bedrock_provider.auth_mode,
        credentials_configured=bedrock_provider.credentials_configured,
        inference_profile_configured=inference_profile_configured,
        invocation_apis=invocation_apis,
        streaming=streaming,
        converse=converse,
        converse_stream=converse_stream,
        invoke_model=invoke_model,
        **embedding_metadata,
    )


def _configured_embedding_metadata(provider_id: str) -> _EmbeddingMetadata:
    if os.environ.get("AGENTRIX_EMBEDDING_PROVIDER") != provider_id:
        return {}
    credential_env = {
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "ollama": None,
        "bedrock": None,
    }.get(provider_id)
    credential = None if credential_env is None else os.environ.get(credential_env)
    secrets = (
        _bedrock_credential_env_values() if provider_id == "bedrock" else (credential,)
    )
    model_id = _safe_model_id(os.environ.get("AGENTRIX_EMBEDDING_MODEL"), secrets)
    try:
        dimensions = int(os.environ.get("AGENTRIX_EMBEDDING_DIMENSION", ""))
    except ValueError:
        return {}
    if model_id is None or not 1 <= dimensions <= 65_536:
        return {}
    if provider_id == "gemini" and not 128 <= dimensions <= 3_072:
        return {}
    if provider_id == "bedrock" and dimensions not in {256, 512, 1024}:
        return {}
    return {
        "embedding_profile": f"{provider_id}:{model_id}:{dimensions}",
        "embedding_model_id": model_id,
        "embedding_dimensions": dimensions,
    }


def _configured_model_capabilities(
    environment_name: str,
    model_id: str,
    allowed_capabilities: tuple[str, ...],
) -> dict[str, tuple[str, ...]]:
    raw = os.environ.get(environment_name)
    if raw is None:
        return {}
    if len(raw) > 256 or any(ord(character) < 32 for character in raw):
        raise ValueError(f"{environment_name} must contain bounded capability names")
    if not raw.strip():
        return {model_id: ()}
    capabilities = tuple(value.strip() for value in raw.split(","))
    if (
        any(not value for value in capabilities)
        or len(set(capabilities)) != len(capabilities)
        or any(value not in allowed_capabilities for value in capabilities)
    ):
        raise ValueError(f"{environment_name} contains unsupported model capabilities")
    return {model_id: capabilities}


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


def _bedrock_credential_env_values() -> tuple[str | None, ...]:
    """Return credential environment values only for local leak detection."""
    return tuple(
        os.environ.get(name)
        for name in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_SECURITY_TOKEN",
            "AWS_BEARER_TOKEN_BEDROCK",
            "AWS_CONTAINER_AUTHORIZATION_TOKEN",
        )
    )


def _configured_secret(value: str | None) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _identifier(value: str, field: str, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.encode("utf-8")) > limit
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} must be non-empty bounded text")
    return value
