"""Optional async Gemini chat adapter using Google's official Gen AI SDK."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import math
import os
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
    MAX_MANAGED_PAYLOAD_BYTES,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    TokenUsage,
    to_json_object,
)
from agentrix.managed.providers import (
    ProviderCapabilities,
    require_provider_capabilities,
)
from agentrix.scenarios.models import JsonValue

_GOOGLE_API_BASE_URL = "https://generativelanguage.googleapis.com"
_GOOGLE_API_VERSION = "v1beta"


class GeminiProvider:
    """Managed chat adapter; credentials and SDK creation are lazy.

    The provider never executes returned function calls. Requests that declare
    functions disable the SDK's automatic function calling and return normalized
    calls for the Agentrix runtime to handle.
    """

    capabilities = ProviderCapabilities(
        tool_calls=True,
        endpoint_check=True,
        system_instructions=True,
        multi_turn=True,
        structured_outputs=True,
        supports_seed=True,
        continuation_metadata=("gemini_thought_signature",),
    )

    def __init__(
        self,
        *,
        api_key_env: str = "GEMINI_API_KEY",
        timeout_seconds: float = 30.0,
        max_retries: int = 0,
        client: object | None = None,
    ) -> None:
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive and finite.")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer from 0 through 5.")
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise ValueError("api_key_env must name an environment variable.")
        self._api_key_env = api_key_env
        self._timeout = float(timeout_seconds)
        self._max_retries = max_retries
        self._client = client

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        require_provider_capabilities(self, request)
        _validate_model_parameters(request)
        _validate_gemini_tool_history(request)
        if request.tools and request.response_format is not None:
            raise ProviderCapabilityError(
                "combining Gemini function calling and structured output"
            )
        client = self._client
        if client is None:
            client = self._create_client()
            self._client = client
        sdk = _google_genai()
        contents, system_instruction = _request_contents(sdk, request.messages)
        config = _generate_config(sdk, request, system_instruction)

        for attempt in range(self._max_retries + 1):
            try:
                async with asyncio.timeout(self._timeout):
                    raw = await cast(Any, client).aio.models.generate_content(
                        model=request.model,
                        contents=contents,
                        config=config,
                    )
                return _parse_response(raw, model_id=request.model)
            except asyncio.CancelledError:
                raise
            except ManagedCallError as error:
                retryable = error.code in {"provider_rate_limit", "provider_connection"}
                if not retryable or attempt >= self._max_retries:
                    raise
                await asyncio.sleep(min(0.25 * (2**attempt), 2.0))
            except Exception as error:
                normalized = _provider_error(error)
                retryable = normalized.code in {
                    "provider_rate_limit",
                    "provider_connection",
                }
                if not retryable or attempt >= self._max_retries:
                    raise normalized from None
                await asyncio.sleep(min(0.25 * (2**attempt), 2.0))
        raise AssertionError("bounded retry loop must return or raise")

    async def check_endpoint(self) -> None:
        """Make one bounded catalog request without generating model output."""
        client = self._client
        if client is None:
            client = self._create_client()
            self._client = client
        sdk = _google_genai()
        try:
            config = cast(Any, sdk).types.ListModelsConfig(page_size=1)
            async with asyncio.timeout(self._timeout):
                await cast(Any, client).aio.models.list(config=config)
        except asyncio.CancelledError:
            raise
        except ManagedCallError:
            raise
        except Exception as error:
            raise ProviderEndpointProbeError(
                endpoint_reachability_from_error(error)
            ) from None

    def _create_client(self) -> object:
        api_key = os.environ.get(self._api_key_env)
        if api_key is None or not api_key.strip():
            raise ProviderConfigurationError(
                f"Set the {self._api_key_env} environment variable to use "
                "the Gemini provider."
            )
        sdk = _google_genai()
        try:
            client_factory = cast(Any, sdk).Client
            http_options = cast(Any, sdk).types.HttpOptions(
                base_url=_GOOGLE_API_BASE_URL,
                api_version=_GOOGLE_API_VERSION,
                timeout=max(1, int(self._timeout * 1000)),
                retry_options=cast(Any, sdk).types.HttpRetryOptions(attempts=1),
            )
            return client_factory(api_key=api_key, http_options=http_options)
        except OptionalProviderDependencyError:
            raise
        except Exception:
            raise ProviderConfigurationError(
                "The Gemini client could not be configured."
            ) from None


def _google_genai() -> object:
    try:
        return importlib.import_module("google.genai")
    except ImportError:
        raise OptionalProviderDependencyError(provider="gemini") from None


def _request_contents(
    sdk: object, messages: tuple[ModelMessage, ...]
) -> tuple[list[object], str | None]:
    types = cast(Any, sdk).types
    instructions: list[str] = []
    contents: list[object] = []
    for message in messages:
        if message.role in ("system", "developer"):
            if message.content.strip():
                instructions.append(message.content)
            continue
        parts: list[object] = []
        if message.role == "tool":
            if not message.name:
                raise ProviderCapabilityError("tool results with a function name")
            response = _tool_result_payload(message.content)
            kwargs: dict[str, object] = {
                "name": message.name,
                "response": response,
            }
            if message.tool_call_id is not None:
                kwargs["id"] = message.tool_call_id
            parts.append(types.Part.from_function_response(**kwargs))
            contents.append(types.Content(role="user", parts=parts))
            continue

        if message.content:
            parts.append(types.Part(text=message.content))
        for call in message.tool_calls:
            call_data: dict[str, object] = {
                "name": call.name,
                "args": dict(call.arguments),
            }
            if call.call_id is not None:
                call_data["id"] = call.call_id
            signature = call.provider_metadata.get("gemini_thought_signature")
            parts.append(
                types.Part(
                    function_call=types.FunctionCall(**call_data),
                    **(
                        {"thought_signature": signature}
                        if signature is not None
                        else {}
                    ),
                )
            )
        if not parts:
            raise ProviderConfigurationError(
                "Gemini conversation messages must contain text or tool calls."
            )
        role = "model" if message.role == "assistant" else "user"
        contents.append(types.Content(role=role, parts=parts))
    if not contents:
        raise ProviderConfigurationError(
            "Gemini requests require at least one user, assistant, or tool message."
        )
    system_instruction = "\n\n".join(instructions) if instructions else None
    return contents, system_instruction


def _tool_result_payload(content: str) -> dict[str, object]:
    try:
        encoded_size = len(content.encode("utf-8"))
    except UnicodeError:
        raise ProviderConfigurationError(
            "Gemini tool result must be valid UTF-8."
        ) from None
    if encoded_size > MAX_MANAGED_PAYLOAD_BYTES:
        raise ProviderConfigurationError("Gemini tool result exceeds the size limit.")
    try:
        value = json.loads(content)
    except (json.JSONDecodeError, UnicodeError):
        return {"result": content}
    try:
        return cast(
            dict[str, object],
            to_json_object(value if isinstance(value, dict) else {"result": value}),
        )
    except (TypeError, ValueError):
        raise ProviderConfigurationError(
            "Gemini tool result must be bounded strict JSON."
        ) from None


def _generate_config(
    sdk: object, request: ModelRequest, system_instruction: str | None
) -> object:
    types = cast(Any, sdk).types
    parameters = request.parameters
    config: dict[str, object] = {}
    if system_instruction is not None:
        config["system_instruction"] = system_instruction
    if parameters.temperature is not None:
        config["temperature"] = parameters.temperature
    if parameters.top_p is not None:
        config["top_p"] = parameters.top_p
    if parameters.max_tokens is not None:
        config["max_output_tokens"] = parameters.max_tokens
    if parameters.seed is not None:
        config["seed"] = parameters.seed
    if parameters.stop is not None:
        config["stop_sequences"] = list(parameters.stop)
    if request.tools:
        declarations = [
            types.FunctionDeclaration(
                name=tool.name,
                description=tool.description,
                parameters_json_schema=dict(tool.parameters),
            )
            for tool in request.tools
        ]
        config["tools"] = [types.Tool(function_declarations=declarations)]
        config["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(
            disable=True
        )
    response_format = request.response_format
    if response_format is not None:
        config["response_mime_type"] = "application/json"
        if response_format.type == "json_schema":
            if response_format.json_schema is None:
                raise ProviderConfigurationError(
                    "Gemini JSON schema output requires an object schema."
                )
            config["response_json_schema"] = dict(response_format.json_schema)
    return types.GenerateContentConfig(**config)


def _validate_model_parameters(request: ModelRequest) -> None:
    if _uses_required_thought_signatures(request.model) and (
        request.parameters.temperature is not None
        or request.parameters.top_p is not None
    ):
        raise ProviderCapabilityError(
            "temperature/top_p generation settings for Gemini 3 models"
        )


def _uses_required_thought_signatures(model_id: str) -> bool:
    return model_id.rsplit("/", maxsplit=1)[-1].casefold().startswith("gemini-3")


def _validate_gemini_tool_history(request: ModelRequest) -> None:
    if not _uses_required_thought_signatures(request.model):
        return
    for message in request.messages:
        if message.role != "assistant" or not message.tool_calls:
            continue
        # Gemini 3 puts the signature on the first function-call part in a
        # parallel call response; subsequent calls in that same part group may
        # legitimately have no signature of their own.
        signature = message.tool_calls[0].provider_metadata.get(
            "gemini_thought_signature"
        )
        if not isinstance(signature, str) or not signature.strip():
            raise ProviderCapabilityError(
                "Gemini 3 function-call history with thought signatures"
            )


def _parse_response(raw: object, *, model_id: str) -> ModelResponse:
    request_id = _safe_identifier(getattr(raw, "_request_id", None))
    try:
        candidates = getattr(raw, "candidates", None)
        prompt_feedback = getattr(raw, "prompt_feedback", None)
        prompt_block = _safe_enum(getattr(prompt_feedback, "block_reason", None))
        if not isinstance(candidates, (list, tuple)):
            raise ValueError
        if not candidates:
            if _is_safety_reason(prompt_block):
                return _safety_response(raw, request_id, "SAFETY")
            raise ValueError
        if len(candidates) != 1:
            raise ValueError
        candidate = candidates[0]
        finish_reason = _safe_enum(getattr(candidate, "finish_reason", None))
        if _is_safety_reason(finish_reason) or _is_safety_reason(prompt_block):
            return _safety_response(raw, request_id, finish_reason or prompt_block)
        candidate_content = getattr(candidate, "content", None)
        parts = getattr(candidate_content, "parts", None)
        if not isinstance(parts, (list, tuple)):
            raise ValueError
        text_parts: list[str] = []
        calls: list[ModelToolCall] = []
        for part in parts:
            if getattr(part, "thought", False):
                continue
            text = getattr(part, "text", None)
            if text is not None:
                if not isinstance(text, str):
                    raise ValueError
                text_parts.append(text)
            function_call = getattr(part, "function_call", None)
            if function_call is not None:
                name = getattr(function_call, "name", None)
                arguments = getattr(function_call, "args", None)
                call_id_raw = getattr(function_call, "id", None)
                if not isinstance(name, str):
                    raise ValueError
                if call_id_raw is not None and _safe_identifier(call_id_raw) is None:
                    raise ValueError
                provider_metadata: dict[str, JsonValue] = {}
                thought_signature = getattr(part, "thought_signature", None)
                if thought_signature is not None:
                    if isinstance(thought_signature, bytes):
                        thought_signature = base64.b64encode(thought_signature).decode(
                            "ascii"
                        )
                    if not isinstance(thought_signature, str):
                        raise ValueError
                    provider_metadata["gemini_thought_signature"] = thought_signature
                calls.append(
                    ModelToolCall(
                        call_id=(
                            _safe_identifier(call_id_raw)
                            if call_id_raw is not None
                            else None
                        ),
                        name=name,
                        arguments=to_json_object(arguments),
                        provider_metadata=provider_metadata,
                    )
                )
        content = "".join(text_parts)
        if not content.strip() and not calls:
            raise ValueError
        if _uses_required_thought_signatures(model_id) and calls:
            signature = calls[0].provider_metadata.get("gemini_thought_signature")
            if not isinstance(signature, str) or not signature.strip():
                raise ValueError
        return ModelResponse(
            content=content,
            tool_calls=tuple(calls),
            usage=_parse_usage(getattr(raw, "usage_metadata", None)),
            provider_model_id=_safe_identifier(getattr(raw, "model_version", None)),
            provider_request_id=request_id,
            finish_reason=finish_reason,
            provider_metadata=_safe_metadata(raw),
        )
    except Exception:
        raise MalformedModelResponseError(provider_request_id=request_id) from None


def _safety_response(
    raw: object, request_id: str | None, finish_reason: str | None
) -> ModelResponse:
    return ModelResponse(
        content="",
        usage=_parse_usage(getattr(raw, "usage_metadata", None)),
        provider_model_id=_safe_identifier(getattr(raw, "model_version", None)),
        provider_request_id=request_id,
        finish_reason=finish_reason or "SAFETY",
        safety_blocked=True,
        provider_metadata=_safe_metadata(raw),
    )


def _parse_usage(value: object | None) -> TokenUsage | None:
    if value is None:
        return None
    input_tokens = getattr(value, "prompt_token_count", None)
    output_tokens = getattr(value, "candidates_token_count", None)
    total_tokens = getattr(value, "total_token_count", None)
    if (
        type(input_tokens) is not int
        or input_tokens < 0
        or type(output_tokens) is not int
        or output_tokens < 0
        or type(total_tokens) is not int
        or total_tokens < 0
    ):
        return None
    try:
        return TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )
    except (TypeError, ValueError):
        return None


def _safe_metadata(raw: object) -> dict[str, JsonValue]:
    metadata: dict[str, JsonValue] = {}
    model_version = _safe_scalar(getattr(raw, "model_version", None))
    if model_version is not None:
        metadata["model_version"] = cast(JsonValue, model_version)
    response_metadata = getattr(raw, "response_metadata", None)
    api_version = _safe_scalar(getattr(response_metadata, "api_version", None))
    if api_version is not None:
        metadata["api_version"] = cast(JsonValue, api_version)
    return metadata


def _safe_scalar(value: object) -> str | int | float | bool | None:
    if type(value) in (str, int, float, bool):
        if isinstance(value, str) and (
            not value.strip()
            or len(value) > 256
            or any(ord(character) < 32 for character in value)
        ):
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return cast(str | int | float | bool, value)
    return None


def _safe_identifier(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    if any(ord(character) < 32 for character in value):
        return None
    return value


def _safe_enum(value: object) -> str | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    if isinstance(name, str):
        value = name
    elif not isinstance(value, str):
        value = str(value)
    return _safe_identifier(value)


def _is_safety_reason(value: str | None) -> bool:
    return value is not None and value.upper() in {
        "SAFETY",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "JAILBREAK",
    }


def _provider_error(error: Exception) -> ManagedCallError:
    request_id = _safe_identifier(getattr(error, "request_id", None))
    status = _status_code(error)
    name = type(error).__name__.casefold()
    if isinstance(error, TimeoutError) or "timeout" in name or status in (408, 504):
        return ProviderTimeoutError(provider_request_id=request_id)
    if status in (401, 403):
        return ProviderAuthenticationError(provider_request_id=request_id)
    if status == 404:
        return ProviderModelNotFoundError()
    if status == 429:
        return ProviderRateLimitError(provider_request_id=request_id)
    if status is not None and status >= 500:
        return ProviderConnectionError()
    return ModelProviderError(
        exception_type=type(error).__name__, provider_request_id=request_id
    )


def _status_code(error: Exception) -> int | None:
    for value in (
        getattr(error, "code", None),
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        if type(value) is int and 100 <= value <= 599:
            return value
    return None
