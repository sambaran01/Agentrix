"""Optional AWS Bedrock provider using the existing managed-model contract.

The synchronous boto3 SDK runs in worker threads. Model/API compatibility is
resolved before inference; provider errors never trigger an API fallback.
"""

from __future__ import annotations

import asyncio
import configparser
import importlib
import json
import math
import os
import re
import threading
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from agentrix.managed.bedrock_auth import BedrockAuthMode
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
    MAX_MANAGED_PAYLOAD_BYTES,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    TokenUsage,
)
from agentrix.managed.providers import (
    ProviderCapabilities,
    require_provider_capabilities,
)
from agentrix.scenarios.models import JsonValue

BedrockAPI = Literal["auto", "converse", "invoke"]
BedrockInvocationAPI = Literal["converse", "converse_stream", "invoke_model"]
BedrockInvokeFamily = Literal["amazon_titan_text", "anthropic_messages"]
_DEFAULT_MAX_TOKENS = 1024
_MAX_RESPONSE_BYTES = MAX_MANAGED_PAYLOAD_BYTES
_SAFE_PROFILE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_SAFE_REGION_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_BARE_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9_.:-]*$")
_BEDROCK_MODEL_ARN = re.compile(
    r"^arn:(?:aws|aws-us-gov|aws-cn):bedrock:[a-z0-9-]{1,64}:"
    r"(?P<account>[0-9]{12})?:(?P<resource>foundation-model|inference-profile)/"
    r"(?P<model>[a-z0-9][a-z0-9_.:-]*)$"
)
_INFERENCE_PROFILE_PREFIXES = ("us.", "eu.", "apac.", "global.")


@dataclass(frozen=True)
class BedrockModelCapabilities:
    """Declared feature support for one model/API combination.

    The built-in family catalog is deliberately conservative. Account and
    regional availability are separate and can only be reported by the
    explicit ``check_model_availability`` operation.
    """

    api: BedrockAPI = "auto"
    streaming: bool = False
    tool_calls: bool = False
    structured_outputs: bool = False
    system_instructions: bool = True
    multi_turn: bool = True
    embeddings: bool = False
    image_input: bool = False
    context_limit: int | None = None
    availability_constraints: tuple[str, ...] = ()
    requires_inference_profile: bool | None = None
    invoke_family: BedrockInvokeFamily | None = None

    def __post_init__(self) -> None:
        if self.api not in ("auto", "converse", "invoke"):
            raise ValueError("api must be auto, converse, or invoke")
        for field_name in (
            "streaming",
            "tool_calls",
            "structured_outputs",
            "system_instructions",
            "multi_turn",
            "embeddings",
            "image_input",
        ):
            if type(getattr(self, field_name)) is not bool:
                raise ValueError(f"{field_name} must be a boolean")
        if (
            self.requires_inference_profile is not None
            and type(self.requires_inference_profile) is not bool
        ):
            raise ValueError("requires_inference_profile must be boolean or null")
        if self.context_limit is not None and (
            type(self.context_limit) is not int or self.context_limit <= 0
        ):
            raise ValueError("context_limit must be a positive integer or null")
        if (
            not isinstance(self.availability_constraints, tuple)
            or len(self.availability_constraints) > 8
            or any(
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 256
                or any(ord(character) < 32 for character in value)
                for value in self.availability_constraints
            )
        ):
            raise ValueError("availability_constraints must be bounded text values")
        if self.invoke_family not in (None, "amazon_titan_text", "anthropic_messages"):
            raise ValueError("invoke_family is not implemented by Agentrix")
        if self.api == "invoke" and self.invoke_family is None:
            raise ValueError(
                "InvokeModel requires an explicitly supported family schema"
            )
        if self.api != "invoke" and self.invoke_family is not None:
            raise ValueError("invoke_family is valid only with api='invoke'")
        if self.api == "invoke" and self.streaming:
            raise ValueError("InvokeModel streaming is not implemented by this adapter")
        if self.api == "invoke" and self.structured_outputs:
            raise ValueError("structured outputs are not implemented for InvokeModel")
        if (
            self.api == "invoke"
            and self.invoke_family == "amazon_titan_text"
            and self.tool_calls
        ):
            raise ValueError(
                "the Titan text InvokeModel adapter does not support tools"
            )


@dataclass(frozen=True)
class BedrockStreamEvent:
    """A normalized event from ConverseStream.

    Tool arguments are partial JSON strings until the tool-use block completes;
    consumers must not parse or execute them before receiving the full call.
    """

    kind: Literal[
        "text_delta", "tool_use_start", "tool_use_delta", "message_stop", "metadata"
    ]
    block_index: int | None = None
    text: str | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    arguments_delta: str | None = None
    stop_reason: str | None = None
    usage: TokenUsage | None = None
    provider_request_id: str | None = None


@dataclass(frozen=True)
class BedrockModelAvailability:
    model_id: str
    region: str | None
    region_available: bool | None
    entitlement_available: bool | None
    authorized: bool | None
    agreement_status: str | None
    profile_status: str | None = None


class _BedrockStreamFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__("Bedrock stream returned a structured error event.")
        self.response = {"Error": {"Code": code}}


def _known_model_capabilities(model_id: str) -> BedrockModelCapabilities | None:
    """Resolve a safe model ID through the bounded family-profile cache."""
    if _safe_model_id(model_id) is None:
        return None
    return _cached_known_model_capabilities(model_id)


def _builtin_family_model_id(model_id: str) -> str | None:
    """Extract only a known Bedrock model-ID form before matching families."""
    normalized = model_id.casefold()
    arn = _BEDROCK_MODEL_ARN.fullmatch(normalized)
    if arn is not None:
        resource = arn.group("resource")
        normalized = arn.group("model")
        if resource == "foundation-model" and (
            arn.group("account") is not None
            or normalized.startswith(_INFERENCE_PROFILE_PREFIXES)
        ):
            return None
        if resource == "inference-profile" and not normalized.startswith(
            _INFERENCE_PROFILE_PREFIXES
        ):
            return None
    elif _BARE_MODEL_ID.fullmatch(normalized) is None:
        return None
    if normalized.startswith(_INFERENCE_PROFILE_PREFIXES):
        normalized = normalized.split(".", 1)[1]
    return normalized


@lru_cache(maxsize=256)
def _cached_known_model_capabilities(
    model_id: str,
) -> BedrockModelCapabilities | None:
    """Resolve conservative, documented model-family defaults.

    Model IDs may be bare IDs, inference-profile IDs, or ARNs. Unknown models
    need an exact descriptor so Agentrix never guesses an InvokeModel schema.
    """
    normalized = _builtin_family_model_id(model_id)
    if normalized is None:
        return None
    nova_chat_family = any(
        normalized.startswith(marker)
        for marker in (
            "amazon.nova-micro-",
            "amazon.nova-lite-",
            "amazon.nova-pro-",
            "amazon.nova-2-lite-",
        )
    )
    claude_converse_family = any(
        normalized.startswith(marker)
        for marker in (
            "anthropic.claude-3-",
            "anthropic.claude-haiku-4",
            "anthropic.claude-sonnet-4",
            "anthropic.claude-opus-4",
            "anthropic.claude-fable-5",
            "anthropic.claude-mythos-5.1",
        )
    )
    if nova_chat_family or claude_converse_family:
        return BedrockModelCapabilities(
            api="converse",
            streaming=True,
            tool_calls=True,
            system_instructions=True,
            multi_turn=True,
        )
    if normalized.startswith("meta.llama3-"):
        return BedrockModelCapabilities(
            api="converse",
            streaming=True,
            system_instructions=True,
            multi_turn=True,
        )
    if normalized.startswith("cohere.command-r-"):
        return BedrockModelCapabilities(
            api="converse",
            streaming=True,
            system_instructions=True,
            multi_turn=True,
        )
    if any(
        normalized.startswith(marker)
        for marker in (
            "ai21.jamba1.5-",
            "deepseek-r1-",
            "deepseek-v3.1-",
            "deepseek-v3.2-",
            "mistral.devstral-2-",
            "mistral.magistral-small-2509",
            "qwen.qwen3-",
            "qwen.qwen3_",
            "openai.gpt-oss-",
            "zai.glm-4.7",
            "zai.glm-5",
        )
    ):
        return BedrockModelCapabilities(
            api="converse",
            streaming=True,
            system_instructions=True,
            multi_turn=True,
        )
    if any(
        normalized.startswith(marker)
        for marker in (
            "amazon.titan-text-express-v1",
            "amazon.titan-text-lite-v1",
        )
    ):
        return BedrockModelCapabilities(
            api="invoke",
            system_instructions=True,
            multi_turn=True,
            invoke_family="amazon_titan_text",
        )
    return None


def bedrock_model_capabilities(model_id: str) -> BedrockModelCapabilities | None:
    """Return the conservative built-in family profile, if known."""
    if _safe_model_id(model_id) is None:
        return None
    return _known_model_capabilities(model_id)


def _safe_model_id(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _import_boto3() -> tuple[object, object]:
    try:
        boto3 = importlib.import_module("boto3")
        config_module = importlib.import_module("botocore.config")
    except ImportError:
        raise OptionalProviderDependencyError(provider="bedrock") from None
    config_class = getattr(config_module, "Config", None)
    if not callable(config_class):
        raise ProviderConfigurationError(
            "The installed AWS SDK does not expose botocore Config."
        )
    return boto3, config_class


class BedrockProvider:
    """AWS Bedrock adapter for the Agentrix managed-model boundary.

    ``boto3`` is imported only when a non-injected client is first needed.
    Credentials resolve through the standard AWS chain; only an optional
    profile and region are passed to boto3. No credential is copied into
    response metadata or records.
    """

    capabilities = ProviderCapabilities(
        conditional_capabilities=(
            "system_instructions",
            "multi_turn",
            "tool_calls",
            "structured_outputs",
            "seed",
        )
    )

    def __init__(
        self,
        *,
        region_name: str | None = None,
        profile_name: str | None = None,
        auth_mode: str | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        default_max_tokens: int = _DEFAULT_MAX_TOKENS,
        model_capabilities: Mapping[str, BedrockModelCapabilities] | None = None,
        client: object | None = None,
        control_client: object | None = None,
    ) -> None:
        if region_name is not None and (
            not isinstance(region_name, str)
            or not _SAFE_REGION_NAME.fullmatch(region_name)
        ):
            raise ValueError("region_name must be a safe AWS region identifier")
        if profile_name is not None and (
            not isinstance(profile_name, str)
            or not _SAFE_PROFILE_NAME.fullmatch(profile_name)
        ):
            raise ValueError("profile_name must be a safe AWS profile identifier")
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or not 0.1 <= timeout_seconds <= 120
        ):
            raise ValueError("timeout_seconds must be between 0.1 and 120")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 through 5")
        if type(default_max_tokens) is not int or not 1 <= default_max_tokens <= 65_536:
            raise ValueError("default_max_tokens must be from 1 through 65536")
        if model_capabilities is not None:
            if (
                not isinstance(model_capabilities, Mapping)
                or len(model_capabilities) > 64
            ):
                raise ValueError("model_capabilities must map at most 64 model IDs")
            frozen: dict[str, BedrockModelCapabilities] = {}
            for model_id, profile in model_capabilities.items():
                safe_model_id = _safe_model_id(model_id)
                if safe_model_id is None:
                    raise ValueError("model capability keys must be safe model IDs")
                if not isinstance(profile, BedrockModelCapabilities):
                    raise ValueError(
                        "model capabilities must use BedrockModelCapabilities"
                    )
                frozen[safe_model_id] = profile
            self._model_capabilities = MappingProxyType(frozen)
        else:
            self._model_capabilities = MappingProxyType({})

        from agentrix.managed.bedrock_auth import resolve_auth_mode

        self._auth_mode = resolve_auth_mode(auth_mode)
        self._configured_region = region_name
        self._configured_profile = profile_name
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = max_retries
        self._default_max_tokens = default_max_tokens
        self._client = client
        self._control_client = control_client
        self._client_lock = threading.Lock()

    @property
    def auth_mode(self) -> BedrockAuthMode:
        """Safe selected authentication mode, never credentials or token lifetime."""
        return self._auth_mode

    @property
    def region_name(self) -> str | None:
        """Configured region only; no SDK credential/metadata lookup occurs."""
        return self._configured_region or _local_region(self.profile_name)

    @property
    def profile_name(self) -> str | None:
        if self._auth_mode in {"api_key", "iam"}:
            return None
        return (
            self._configured_profile
            or os.environ.get("AWS_PROFILE")
            or os.environ.get("AWS_DEFAULT_PROFILE")
        )

    @property
    def credential_configuration_present(self) -> bool | None:
        """Best-effort local configuration presence, never IAM identity proof.

        Returns ``None`` for sources such as instance/container roles and custom
        credential providers whose availability cannot safely be discovered
        without resolving credentials or contacting AWS metadata services.
        """
        from agentrix.managed.bedrock_auth import credential_presence

        if self._auth_mode in {"api_key", "iam"}:
            return credential_presence(self._auth_mode)
        # A named profile is explicitly passed to boto3 in profile mode, so its
        # credential hint must not be shadowed by unrelated environment keys.
        named_profile = (
            self._auth_mode == "aws_profile" and self.profile_name is not None
        )
        access_key = not named_profile and bool(
            os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
        )
        secret_key = not named_profile and bool(
            os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
        )
        if access_key or secret_key:
            return access_key and secret_key
        token_path = (
            None if named_profile else os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE")
        )
        if token_path:
            return Path(token_path).is_file()
        if not named_profile and any(
            os.environ.get(name)
            for name in (
                "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
                "AWS_CONTAINER_CREDENTIALS_FULL_URI",
            )
        ):
            return True

        profile = self.profile_name or "default"
        profile_found = False
        credentials_path, config_path = _aws_config_paths()
        for path, section in (
            (credentials_path, profile),
            (config_path, "default" if profile == "default" else f"profile {profile}"),
        ):
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(path, encoding="utf-8")
            except (OSError, configparser.Error):
                continue
            if section not in parser:
                continue
            profile_found = True
            values = parser[section]
            if any(
                key in values
                for key in (
                    "aws_access_key_id",
                    "credential_process",
                    "credential_source",
                    "role_arn",
                    "web_identity_token_file",
                    "sso_session",
                    "sso_start_url",
                )
            ):
                return True
        if (
            self._configured_profile is not None
            or os.environ.get("AWS_PROFILE")
            or os.environ.get("AWS_DEFAULT_PROFILE")
        ):
            return False
        if profile_found:
            return False
        return None

    @property
    def credentials_configured(self) -> bool | None:
        """Alias used by Studio; this is local presence, not AWS auth proof."""
        return self.credential_configuration_present

    @property
    def configured_invocation_strategies(self) -> Mapping[str, BedrockInvocationAPI]:
        """Safe exact-model overrides configured by the caller."""
        strategies: dict[str, BedrockInvocationAPI] = {}
        for model_id in self._model_capabilities:
            api = self.api_for_model(model_id)
            if api is not None:
                strategies[model_id] = api
        return MappingProxyType(strategies)

    @property
    def configured_model_capabilities(
        self,
    ) -> Mapping[str, BedrockModelCapabilities]:
        return self._model_capabilities

    def capabilities_for_model(self, model_id: str) -> ProviderCapabilities:
        profile = self._resolve_profile(model_id, fail_closed=False)
        if profile is None:
            return ProviderCapabilities()
        return ProviderCapabilities(
            streaming=profile.streaming,
            tool_calls=profile.tool_calls,
            system_instructions=profile.system_instructions,
            multi_turn=profile.multi_turn,
            structured_outputs=profile.structured_outputs,
        )

    def api_for_model(
        self, model_id: str, *, streaming: bool = False
    ) -> BedrockInvocationAPI | None:
        """Return a selected API name without checking account/region access."""
        profile = self._resolve_profile(model_id, fail_closed=False)
        if profile is None:
            return None
        if streaming:
            return (
                "converse_stream"
                if profile.api == "converse" and profile.streaming
                else None
            )
        return (
            "converse"
            if profile.api == "converse"
            else ("invoke_model" if profile.api == "invoke" else None)
        )

    @staticmethod
    def is_inference_profile(model_id: str) -> bool:
        normalized = model_id.casefold()
        return (
            "/inference-profile/" in normalized
            or "/application-inference-profile/" in normalized
            or normalized.startswith(("us.", "eu.", "apac.", "global."))
        )

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        profile = self._resolve_profile(request.model, fail_closed=True)
        assert profile is not None
        require_provider_capabilities(self, request)
        _validate_request_for_profile(request, profile)
        if profile.api == "converse":
            payload = _converse_payload(
                request, default_max_tokens=self._default_max_tokens
            )
            client = await self._get_runtime_client()
            raw = await self._call_sdk(_client_method(client, "converse"), payload)
            return _parse_converse_response(raw, region=self.region_name)
        if profile.api == "invoke":
            body = _invoke_payload(
                request,
                profile,
                default_max_tokens=self._default_max_tokens,
            )
            client = await self._get_runtime_client()
            raw = await self._call_sdk(
                _client_method(client, "invoke_model"),
                {
                    "modelId": request.model,
                    "body": json.dumps(
                        body, separators=(",", ":"), ensure_ascii=False
                    ).encode("utf-8"),
                    "contentType": "application/json",
                    "accept": "application/json",
                },
            )
            return _parse_invoke_response(
                raw,
                family=cast(BedrockInvokeFamily, profile.invoke_family),
                region=self.region_name,
            )
        raise ProviderCapabilityError("a supported Bedrock invocation API")

    async def stream(
        self, request: ModelRequest, /
    ) -> AsyncIterator[BedrockStreamEvent]:
        """Stream normalized ConverseStream events for declared compatible models."""
        profile = self._resolve_profile(request.model, fail_closed=True)
        assert profile is not None
        require_provider_capabilities(self, request)
        _validate_request_for_profile(request, profile)
        if profile.api != "converse" or not profile.streaming:
            raise ProviderCapabilityError("streaming", model_specific=True)
        client = await self._get_runtime_client()
        raw = await self._call_sdk(
            _client_method(client, "converse_stream"),
            _converse_payload(request, default_max_tokens=self._default_max_tokens),
        )
        try:
            stream_obj = _mapping_value(raw, "stream")
            if stream_obj is None or not hasattr(stream_obj, "__iter__"):
                raise MalformedModelResponseError(provider_request_id=_request_id(raw))
            iterator = iter(cast(Any, stream_obj))
            while True:
                has_event, event = await asyncio.to_thread(_next_stream_event, iterator)
                if not has_event:
                    break
                normalized = _normalize_stream_event(event)
                if normalized is not None:
                    yield normalized
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            raise _classify_bedrock_error(error) from None
        finally:
            close = getattr(locals().get("stream_obj"), "close", None)
            if callable(close):
                try:
                    await asyncio.to_thread(close)
                except Exception:
                    pass
        request_id = _request_id(raw)
        if request_id is not None:
            yield BedrockStreamEvent(kind="metadata", provider_request_id=request_id)

    async def check_model_availability(self, model_id: str) -> BedrockModelAvailability:
        """Explicitly query region/account availability using Bedrock control plane.

        This method performs an AWS request and is never called on construction,
        during capability discovery, or while rendering the Studio page.
        """
        safe_model_id = _safe_model_id(model_id)
        if safe_model_id is None:
            raise ValueError("model_id must be a safe Bedrock model identifier")
        client = await self._get_control_client()
        if self.is_inference_profile(safe_model_id):
            raw = await self._call_sdk(
                _client_method(client, "get_inference_profile"),
                {"inferenceProfileIdentifier": safe_model_id},
            )
            try:
                if not isinstance(raw, Mapping):
                    raise ValueError("inference profile response must be an object")
                status = _provider_identifier(raw.get("status"))
                if status is None:
                    raise ValueError("inference profile status is invalid")
                return BedrockModelAvailability(
                    model_id=_provider_identifier(raw.get("inferenceProfileId"))
                    or safe_model_id,
                    region=self.region_name,
                    region_available=None,
                    entitlement_available=None,
                    authorized=None,
                    agreement_status=None,
                    profile_status=status,
                )
            except ManagedCallError:
                raise
            except Exception:
                raise MalformedModelResponseError(
                    provider_request_id=_request_id(raw)
                ) from None
        raw = await self._call_sdk(
            _client_method(client, "get_foundation_model_availability"),
            {"modelId": safe_model_id},
        )
        try:
            if not isinstance(raw, Mapping):
                raise ValueError("availability response must be an object")
            agreement = raw.get("agreementAvailability")
            agreement_status = None
            if agreement is not None:
                if not isinstance(agreement, Mapping):
                    raise ValueError("agreementAvailability must be an object")
                candidate = agreement.get("status")
                if candidate is not None:
                    agreement_status = _provider_identifier(candidate)
                    if agreement_status is None:
                        raise ValueError("agreement status is invalid")
            region_available = _availability_bool(raw.get("regionAvailability"))
            entitlement_available = _availability_bool(
                raw.get("entitlementAvailability")
            )
            authorized = _authorization_bool(raw.get("authorizationStatus"))
            return BedrockModelAvailability(
                model_id=_provider_identifier(raw.get("modelId")) or safe_model_id,
                region=self.region_name,
                region_available=region_available,
                entitlement_available=entitlement_available,
                authorized=authorized,
                agreement_status=agreement_status,
            )
        except ManagedCallError:
            raise
        except Exception:
            raise MalformedModelResponseError(
                provider_request_id=_request_id(raw)
            ) from None

    async def _get_runtime_client(self) -> object:
        if self._client is not None:
            return self._client
        return await asyncio.to_thread(self._build_client, "bedrock-runtime")

    async def _get_control_client(self) -> object:
        if self._control_client is not None:
            return self._control_client
        return await asyncio.to_thread(self._build_client, "bedrock")

    def _build_client(self, service_name: str) -> object:
        with self._client_lock:
            existing = (
                self._control_client if service_name == "bedrock" else self._client
            )
            if existing is not None:
                return existing
            boto3, config_class = _import_boto3()
            from agentrix.managed.bedrock_auth import (
                create_session,
                signature_options,
                validate_sdk_auth,
            )

            try:
                config = cast(Any, config_class)(
                    connect_timeout=min(self._timeout_seconds, 10.0),
                    read_timeout=self._timeout_seconds,
                    retries={"mode": "standard", "total_max_attempts": 1},
                    ignore_configured_endpoint_urls=True,
                    **signature_options(self._auth_mode),
                )
                kwargs: dict[str, object] = {"config": config}
                region = self.region_name
                if region is not None:
                    kwargs["region_name"] = region
                profile = self.profile_name
                session = create_session(
                    boto3, self._auth_mode, region=region, profile=profile
                )
                client = session.client(service_name, **kwargs)
                try:
                    validate_sdk_auth(client, self._auth_mode)
                except ProviderConfigurationError:
                    client.close()
                    raise
            except ProviderConfigurationError:
                raise
            except OptionalProviderDependencyError:
                raise
            except Exception:
                raise ProviderConfigurationError(
                    "The AWS Bedrock client could not be configured."
                ) from None
            if service_name == "bedrock":
                self._control_client = client
            else:
                self._client = client
            return client

    async def _call_sdk(self, method: object, kwargs: Mapping[str, object]) -> object:
        from agentrix.managed.bedrock_auth import validate_sdk_auth

        owner = getattr(method, "__self__", None)
        if owner is not None and hasattr(owner, "meta"):
            validate_sdk_auth(owner, self._auth_mode, getattr(method, "__name__", None))
        if not callable(method):
            raise ProviderConfigurationError(
                "The configured AWS client does not implement the requested operation."
            )
        try:
            async with asyncio.timeout(self._timeout_seconds):
                for attempt in range(self._max_retries + 1):
                    try:
                        return await asyncio.to_thread(
                            cast(Any, method), **dict(kwargs)
                        )
                    except asyncio.CancelledError:
                        raise
                    except ManagedCallError:
                        raise
                    except Exception as error:
                        classified = _classify_bedrock_error(error)
                        if (
                            isinstance(classified, ProviderRateLimitError)
                            and attempt < self._max_retries
                        ):
                            await asyncio.sleep(min(0.05 * (2**attempt), 0.5))
                            continue
                        raise classified from None
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            raise ProviderTimeoutError() from None
        raise ProviderRateLimitError()

    def _resolve_profile(
        self, model_id: str, *, fail_closed: bool
    ) -> BedrockModelCapabilities | None:
        safe_model_id = _safe_model_id(model_id)
        profile = self._model_capabilities.get(safe_model_id or "")
        if profile is None or profile.api == "auto":
            profile = _known_model_capabilities(safe_model_id or "")
        if profile is None and fail_closed:
            raise ProviderCapabilityError(
                "a registered Bedrock model/API capability descriptor",
                model_specific=True,
            )
        return profile


def _validate_request_for_profile(
    request: ModelRequest, profile: BedrockModelCapabilities
) -> None:
    if profile.api == "invoke" and profile.invoke_family == "amazon_titan_text":
        if request.tools or any(message.tool_calls for message in request.messages):
            raise ProviderCapabilityError("tool calls")
        if request.response_format is not None:
            raise ProviderCapabilityError("structured outputs")
    if request.parameters.seed is not None:
        raise ProviderCapabilityError("seeded generation")
    if (
        request.parameters.temperature is not None
        and not 0 <= request.parameters.temperature <= 1
    ):
        raise ProviderCapabilityError("temperature outside Bedrock's common 0..1 range")


def _client_method(client: object, name: str) -> object:
    method = getattr(client, name, None)
    if not callable(method):
        raise ProviderConfigurationError(
            "The configured AWS client does not implement the requested operation."
        )
    return method


def _converse_payload(
    request: ModelRequest, *, default_max_tokens: int
) -> dict[str, object]:
    system: list[dict[str, str]] = []
    messages: list[dict[str, object]] = []
    for message in request.messages:
        if message.role in ("system", "developer"):
            system.append({"text": message.content})
            continue
        if message.role == "tool":
            if not message.tool_call_id:
                raise ProviderCapabilityError(
                    "tool results with their provider tool-use ID"
                )
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "toolResult": {
                                "toolUseId": message.tool_call_id,
                                "content": [{"text": message.content}],
                                "status": "success",
                            }
                        }
                    ],
                }
            )
            continue
        content: list[dict[str, object]] = []
        if message.content:
            content.append({"text": message.content})
        if message.role == "assistant":
            for call in message.tool_calls:
                if call.call_id is None:
                    raise ProviderCapabilityError(
                        "assistant tool history with provider-generated tool-use IDs"
                    )
                content.append(
                    {
                        "toolUse": {
                            "toolUseId": call.call_id,
                            "name": call.name,
                            "input": dict(call.arguments),
                        }
                    }
                )
        messages.append({"role": message.role, "content": content})

    parameters = request.parameters
    inference: dict[str, object] = {
        "maxTokens": parameters.max_tokens or default_max_tokens,
    }
    if parameters.temperature is not None:
        inference["temperature"] = parameters.temperature
    if parameters.top_p is not None:
        inference["topP"] = parameters.top_p
    if parameters.stop is not None:
        inference["stopSequences"] = list(parameters.stop)
    payload: dict[str, object] = {
        "modelId": request.model,
        "messages": messages,
        "inferenceConfig": inference,
    }
    if system:
        payload["system"] = system
    if request.tools:
        payload["toolConfig"] = {
            "tools": [
                {
                    "toolSpec": {
                        "name": tool.name,
                        "description": tool.description,
                        "inputSchema": {"json": dict(tool.parameters)},
                    }
                }
                for tool in request.tools
            ]
        }
    if request.response_format is not None:
        response_format = request.response_format
        schema = (
            {"type": "object"}
            if response_format.type == "json_object"
            else dict(cast(Mapping[str, object], response_format.json_schema))
        )
        json_schema: dict[str, object] = {
            "schema": json.dumps(schema, separators=(",", ":"))
        }
        if response_format.name is not None:
            json_schema["name"] = response_format.name
        payload["outputConfig"] = {
            "textFormat": {
                "type": "json_schema",
                "structure": {"jsonSchema": json_schema},
            }
        }
    return payload


def _invoke_payload(
    request: ModelRequest,
    profile: BedrockModelCapabilities,
    *,
    default_max_tokens: int,
) -> dict[str, object]:
    if profile.invoke_family == "amazon_titan_text":
        prompt_parts: list[str] = []
        for message in request.messages:
            label = (
                "System"
                if message.role in ("system", "developer")
                else ("Assistant" if message.role == "assistant" else "User")
            )
            prompt_parts.append(f"{label}: {message.content}")
        prompt_parts.append("Assistant:")
        config: dict[str, object] = {
            "maxTokenCount": request.parameters.max_tokens or default_max_tokens,
        }
        if request.parameters.temperature is not None:
            config["temperature"] = request.parameters.temperature
        if request.parameters.top_p is not None:
            config["topP"] = request.parameters.top_p
        if request.parameters.stop is not None:
            config["stopSequences"] = list(request.parameters.stop)
        return {"inputText": "\n".join(prompt_parts), "textGenerationConfig": config}
    if profile.invoke_family == "anthropic_messages":
        system_parts: list[str] = []
        messages: list[dict[str, object]] = []
        for message in request.messages:
            if message.role in ("system", "developer"):
                system_parts.append(message.content)
                continue
            if message.role == "tool":
                if not message.tool_call_id:
                    raise ProviderCapabilityError(
                        "tool results with their provider tool-use ID"
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": message.tool_call_id,
                                "content": message.content,
                            }
                        ],
                    }
                )
                continue
            blocks: list[dict[str, object]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            if message.role == "assistant":
                for call in message.tool_calls:
                    if call.call_id is None:
                        raise ProviderCapabilityError("assistant tool history IDs")
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.call_id,
                            "name": call.name,
                            "input": dict(call.arguments),
                        }
                    )
            messages.append({"role": message.role, "content": blocks})
        payload: dict[str, object] = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": request.parameters.max_tokens or default_max_tokens,
            "messages": messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if request.parameters.temperature is not None:
            payload["temperature"] = request.parameters.temperature
        if request.parameters.top_p is not None:
            payload["top_p"] = request.parameters.top_p
        if request.parameters.stop is not None:
            payload["stop_sequences"] = list(request.parameters.stop)
        if request.tools:
            payload["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": dict(tool.parameters),
                }
                for tool in request.tools
            ]
        return payload
    raise ProviderCapabilityError("a documented Bedrock InvokeModel family adapter")


def _parse_converse_response(raw: object, *, region: str | None) -> ModelResponse:
    request_id = _request_id(raw)
    try:
        if not isinstance(raw, Mapping):
            raise ValueError("response must be an object")
        output = raw.get("output")
        if not isinstance(output, Mapping):
            raise ValueError("output must be an object")
        message = output.get("message")
        if not isinstance(message, Mapping):
            raise ValueError("message must be an object")
        blocks = message.get("content")
        if not isinstance(blocks, (list, tuple)):
            raise ValueError("message content must be a list")
        text_parts: list[str] = []
        tool_calls: list[ModelToolCall] = []
        for block in blocks:
            if not isinstance(block, Mapping):
                raise ValueError("content block must be an object")
            if "text" in block:
                text = block["text"]
                if not isinstance(text, str):
                    raise ValueError("text block must contain text")
                text_parts.append(text)
            if "toolUse" in block:
                tool_use = block["toolUse"]
                if not isinstance(tool_use, Mapping):
                    raise ValueError("toolUse must be an object")
                tool_id = _provider_identifier(tool_use.get("toolUseId"))
                name = _provider_identifier(tool_use.get("name"))
                arguments = tool_use.get("input")
                if (
                    tool_id is None
                    or name is None
                    or not isinstance(arguments, Mapping)
                ):
                    raise ValueError("toolUse fields are malformed")
                tool_calls.append(
                    ModelToolCall(
                        call_id=tool_id,
                        name=name,
                        arguments=dict(arguments),
                    )
                )
        stop_reason = _provider_identifier(raw.get("stopReason"))
        safety_blocked = stop_reason in {"guardrail_intervened", "content_filtered"}
        content = "".join(text_parts)
        if not content.strip() and not tool_calls and not safety_blocked:
            raise ValueError("response has no content")
        response_model = _provider_identifier(raw.get("modelId"))
        response_metadata = raw.get("ResponseMetadata")
        actual_region = region
        if isinstance(response_metadata, Mapping):
            actual_region = (
                _provider_identifier(response_metadata.get("Region")) or region
            )
        provider_metadata: dict[str, JsonValue] = (
            {"region": actual_region} if actual_region is not None else {}
        )
        return ModelResponse(
            content=content,
            tool_calls=tuple(tool_calls),
            usage=_parse_bedrock_usage(raw.get("usage")),
            provider_model_id=response_model,
            provider_request_id=request_id,
            finish_reason=stop_reason,
            safety_blocked=safety_blocked,
            provider_metadata=provider_metadata,
        )
    except ManagedCallError:
        raise
    except Exception:
        raise MalformedModelResponseError(provider_request_id=request_id) from None


def _parse_invoke_response(
    raw: object, *, family: BedrockInvokeFamily, region: str | None
) -> ModelResponse:
    request_id = _request_id(raw)
    try:
        if not isinstance(raw, Mapping):
            raise ValueError("response must be an object")
        body = raw.get("body")
        data = _read_bounded_body(body)
        payload = json.loads(data)
        if not isinstance(payload, Mapping):
            raise ValueError("model response must be an object")
        if family == "amazon_titan_text":
            results = payload.get("results")
            if not isinstance(results, (list, tuple)) or len(results) != 1:
                raise ValueError("Titan response needs one result")
            result = results[0]
            if not isinstance(result, Mapping) or not isinstance(
                result.get("outputText"), str
            ):
                raise ValueError("Titan outputText is missing")
            finish = _provider_identifier(result.get("completionReason"))
            content = cast(str, result["outputText"])
            usage = None
            response_model = None
            tool_calls: tuple[ModelToolCall, ...] = ()
            safety_blocked = False
        else:
            content_value = payload.get("content")
            if not isinstance(content_value, (list, tuple)):
                raise ValueError("Anthropic content must be a list")
            text_parts: list[str] = []
            calls: list[ModelToolCall] = []
            for block in content_value:
                if not isinstance(block, Mapping):
                    raise ValueError("Anthropic block must be an object")
                kind = block.get("type")
                if kind == "text":
                    text = block.get("text")
                    if not isinstance(text, str):
                        raise ValueError("Anthropic text block is malformed")
                    text_parts.append(text)
                elif kind == "tool_use":
                    call_id = _provider_identifier(block.get("id"))
                    name = _provider_identifier(block.get("name"))
                    arguments = block.get("input")
                    if (
                        call_id is None
                        or name is None
                        or not isinstance(arguments, Mapping)
                    ):
                        raise ValueError("Anthropic tool-use block is malformed")
                    calls.append(
                        ModelToolCall(
                            call_id=call_id, name=name, arguments=dict(arguments)
                        )
                    )
            finish = _provider_identifier(payload.get("stop_reason"))
            content = "".join(text_parts)
            tool_calls = tuple(calls)
            usage = _parse_anthropic_invoke_usage(payload.get("usage"))
            response_model = _provider_identifier(payload.get("model"))
            safety_blocked = finish == "refusal"
        if not content.strip() and not tool_calls and not safety_blocked:
            raise ValueError("model response has no content")
        provider_metadata: dict[str, JsonValue] = (
            {"region": region} if region is not None else {}
        )
        return ModelResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            provider_model_id=response_model,
            provider_request_id=request_id,
            finish_reason=finish,
            safety_blocked=safety_blocked,
            provider_metadata=provider_metadata,
        )
    except ManagedCallError:
        raise
    except Exception:
        raise MalformedModelResponseError(provider_request_id=request_id) from None


def _read_bounded_body(body: object) -> bytes:
    reader = getattr(body, "read", None)
    close = getattr(body, "close", None)
    try:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif callable(reader):
            data = reader(_MAX_RESPONSE_BYTES + 1)
        else:
            raise ValueError("InvokeModel body is not readable")
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, (bytes, bytearray)) or len(data) > _MAX_RESPONSE_BYTES:
            raise ValueError("InvokeModel body exceeds the response bound")
        return bytes(data)
    finally:
        if callable(close):
            close()


def _parse_bedrock_usage(value: object) -> TokenUsage | None:
    if not isinstance(value, Mapping):
        return None
    fields = (
        value.get("inputTokens"),
        value.get("outputTokens"),
        value.get("totalTokens"),
    )
    if any(type(item) is not int or item < 0 for item in fields):
        return None
    return TokenUsage(
        input_tokens=cast(int, fields[0]),
        output_tokens=cast(int, fields[1]),
        total_tokens=cast(int, fields[2]),
    )


def _parse_anthropic_invoke_usage(value: object) -> TokenUsage | None:
    if not isinstance(value, Mapping):
        return None
    fields = (
        value.get("input_tokens"),
        value.get("output_tokens"),
        value.get("total_tokens"),
    )
    if any(type(item) is not int or item < 0 for item in fields):
        return None
    return TokenUsage(
        input_tokens=cast(int, fields[0]),
        output_tokens=cast(int, fields[1]),
        total_tokens=cast(int, fields[2]),
    )


def _normalize_stream_event(value: object) -> BedrockStreamEvent | None:
    if not isinstance(value, Mapping):
        raise MalformedModelResponseError()
    if "contentBlockStart" in value:
        start = value["contentBlockStart"]
        if not isinstance(start, Mapping):
            raise MalformedModelResponseError()
        content = start.get("start")
        if not isinstance(content, Mapping) or "toolUse" not in content:
            return None
        tool = content["toolUse"]
        if not isinstance(tool, Mapping):
            raise MalformedModelResponseError()
        call_id = _provider_identifier(tool.get("toolUseId"))
        name = _provider_identifier(tool.get("name"))
        if call_id is None or name is None:
            raise MalformedModelResponseError()
        index = start.get("contentBlockIndex")
        return BedrockStreamEvent(
            kind="tool_use_start",
            block_index=index if type(index) is int and index >= 0 else None,
            tool_call_id=call_id,
            tool_name=name,
        )
    if "contentBlockDelta" in value:
        delta = value["contentBlockDelta"]
        if not isinstance(delta, Mapping):
            raise MalformedModelResponseError()
        content = delta.get("delta")
        if not isinstance(content, Mapping):
            raise MalformedModelResponseError()
        index = delta.get("contentBlockIndex")
        safe_index = index if type(index) is int and index >= 0 else None
        text = content.get("text")
        if isinstance(text, str):
            return BedrockStreamEvent(
                kind="text_delta", block_index=safe_index, text=text
            )
        tool = content.get("toolUse")
        if isinstance(tool, Mapping) and isinstance(tool.get("input"), str):
            return BedrockStreamEvent(
                kind="tool_use_delta",
                block_index=safe_index,
                arguments_delta=tool["input"],
            )
        raise MalformedModelResponseError()
    if "messageStop" in value:
        message_stop = value["messageStop"]
        if not isinstance(message_stop, Mapping):
            raise MalformedModelResponseError()
        stop_reason = _provider_identifier(message_stop.get("stopReason"))
        return BedrockStreamEvent(kind="message_stop", stop_reason=stop_reason)
    if "metadata" in value:
        metadata = value["metadata"]
        if not isinstance(metadata, Mapping):
            raise MalformedModelResponseError()
        usage = _parse_bedrock_usage(metadata.get("usage"))
        return BedrockStreamEvent(kind="metadata", usage=usage)
    if "messageStart" in value or "contentBlockStop" in value:
        return None
    stream_errors = {
        "accessDeniedException": "AccessDeniedException",
        "internalServerException": "InternalServerException",
        "modelErrorException": "ModelErrorException",
        "modelNotReadyException": "ModelNotReadyException",
        "modelStreamErrorException": "ModelStreamErrorException",
        "modelTimeoutException": "ModelTimeoutException",
        "resourceNotFoundException": "ResourceNotFoundException",
        "serviceUnavailableException": "ServiceUnavailableException",
        "throttlingException": "ThrottlingException",
        "validationException": "ValidationException",
    }
    for event_name, error_code in stream_errors.items():
        if event_name in value:
            raise _classify_bedrock_error(_BedrockStreamFailure(error_code))
    return None


def _next_stream_event(iterator: object) -> tuple[bool, object | None]:
    try:
        return True, next(cast(Any, iterator))
    except StopIteration:
        return False, None


def _classify_bedrock_error(error: Exception) -> ManagedCallError:
    response = getattr(error, "response", None)
    error_info = response.get("Error") if isinstance(response, Mapping) else None
    code_value = error_info.get("Code") if isinstance(error_info, Mapping) else None
    code = code_value if isinstance(code_value, str) else ""
    metadata = (
        response.get("ResponseMetadata") if isinstance(response, Mapping) else None
    )
    status = metadata.get("HTTPStatusCode") if isinstance(metadata, Mapping) else None
    request_id = (
        _provider_identifier(metadata.get("RequestId"))
        if isinstance(metadata, Mapping)
        else None
    )
    name = type(error).__name__.casefold()

    if code in {
        "AccessDeniedException",
        "UnrecognizedClientException",
        "InvalidSignatureException",
        "ExpiredTokenException",
        "ExpiredToken",
        "InvalidBearerTokenException",
        "InvalidClientTokenId",
        "RequestExpired",
        "UnauthorizedException",
    } or status in (401, 403):
        return ProviderAuthenticationError(provider_request_id=request_id)
    if (
        code
        in {
            "ThrottlingException",
            "TooManyRequestsException",
            "ServiceQuotaExceededException",
        }
        or status == 429
    ):
        return ProviderRateLimitError(provider_request_id=request_id)
    if code in {"ResourceNotFoundException", "ModelNotFoundException"} or status == 404:
        return _attach_request_id(ProviderModelNotFoundError(), request_id)
    if code == "ValidationException":
        return ProviderConfigurationError(
            "AWS Bedrock rejected the request configuration."
        )
    if (
        code in {"ModelTimeoutException", "RequestTimeout", "RequestTimeoutException"}
        or status in (408, 504)
        or isinstance(error, TimeoutError)
        or "timeout" in name
    ):
        return ProviderTimeoutError(provider_request_id=request_id)
    if (
        code
        in {
            "ServiceUnavailableException",
            "InternalServerException",
            "ModelNotReadyException",
        }
        or (type(status) is int and status >= 500)
        or isinstance(error, (ConnectionError, OSError))
        or any(
            token in name
            for token in ("connection", "endpointconnection", "closedconnection")
        )
    ):
        return _attach_request_id(ProviderConnectionError(), request_id)
    safe_type = type(error).__name__
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", safe_type):
        safe_type = "AwsError"
    return ModelProviderError(
        exception_type=safe_type,
        provider_request_id=request_id,
    )


def _attach_request_id(
    error: ManagedCallError, request_id: str | None
) -> ManagedCallError:
    if request_id is not None:
        error.provider_request_id = request_id
    return error


def _provider_identifier(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _request_id(raw: object) -> str | None:
    metadata = _mapping_value(raw, "ResponseMetadata")
    if isinstance(metadata, Mapping):
        return _provider_identifier(metadata.get("RequestId"))
    return None


def _mapping_value(value: object, key: str) -> object | None:
    return value.get(key) if isinstance(value, Mapping) else None


def _availability_bool(value: object) -> bool | None:
    if value == "AVAILABLE":
        return True
    if value == "NOT_AVAILABLE":
        return False
    if value is None:
        return None
    raise ValueError("availability status is invalid")


def _authorization_bool(value: object) -> bool | None:
    if value == "AUTHORIZED":
        return True
    if value == "NOT_AUTHORIZED":
        return False
    if value is None:
        return None
    raise ValueError("authorization status is invalid")


def _aws_config_paths() -> tuple[Path, ...]:
    home = Path.home()
    credentials_path = Path(
        os.environ.get(
            "AWS_SHARED_CREDENTIALS_FILE", str(home / ".aws" / "credentials")
        )
    )
    config_path = Path(os.environ.get("AWS_CONFIG_FILE", str(home / ".aws" / "config")))
    return credentials_path, config_path


def _local_region(profile_name: str | None) -> str | None:
    env_region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    if env_region and _SAFE_REGION_NAME.fullmatch(env_region):
        return env_region
    profile = profile_name or "default"
    _, config_path = _aws_config_paths()
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(config_path, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    section = "default" if profile == "default" else f"profile {profile}"
    region = parser.get(section, "region", fallback=None)
    return region if region and _SAFE_REGION_NAME.fullmatch(region) else None
