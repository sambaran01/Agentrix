"""Strict provider-neutral model and retrieval payloads."""

from __future__ import annotations

import base64
import binascii
import math
from typing import Annotated, Any, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from agentrix.scenarios.models import JsonObject

type ModelRole = Literal["system", "developer", "user", "assistant", "tool"]
type NonEmptyString = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]
MAX_MANAGED_PAYLOAD_BYTES = 256 * 1024
MAX_GEMINI_THOUGHT_SIGNATURE_BYTES = 16 * 1024
MAX_MODEL_MESSAGES = 128
MAX_MODEL_TOOLS = 32
MAX_RETRIEVAL_DOCUMENTS = 100
MAX_EMBEDDING_DIMENSION = 65_536
SAFE_PROVIDER_METADATA_KEYS = frozenset(
    {"system_fingerprint", "service_tier", "region", "model_version", "api_version"}
)


class ManagedModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class ModelToolCall(ManagedModel):
    call_id: NonEmptyString | None = None
    name: NonEmptyString
    arguments: JsonObject
    provider_metadata: JsonObject = Field(default_factory=dict)

    @field_validator("arguments", mode="before")
    @classmethod
    def arguments_must_be_json(cls, value: object) -> object:
        from pydantic import TypeAdapter

        validated = TypeAdapter(
            cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
        ).validate_python(value)
        return _validate_bounded_json_object(validated, "tool-call arguments")

    @field_validator("provider_metadata", mode="before")
    @classmethod
    def provider_metadata_must_be_supported(cls, value: object) -> object:
        metadata = _validate_bounded_json_object(value, "tool-call provider metadata")
        if not metadata:
            return metadata
        if set(metadata) != {"gemini_thought_signature"}:
            raise ValueError("tool-call provider metadata contains an unsupported key")
        signature = metadata["gemini_thought_signature"]
        if (
            not isinstance(signature, str)
            or not signature
            or len(signature) > (MAX_GEMINI_THOUGHT_SIGNATURE_BYTES * 4 // 3) + 4
        ):
            raise ValueError("Gemini thought signature is not bounded base64 data")
        try:
            encoded = signature.encode("ascii")
            decoded = base64.b64decode(encoded, validate=True)
        except (UnicodeEncodeError, binascii.Error):
            raise ValueError(
                "Gemini thought signature must be canonical base64"
            ) from None
        if (
            not decoded
            or len(decoded) > MAX_GEMINI_THOUGHT_SIGNATURE_BYTES
            or base64.b64encode(decoded) != encoded
        ):
            raise ValueError("Gemini thought signature must be canonical base64")
        return metadata


class StructuredOutputSpec(ManagedModel):
    type: Literal["json_object", "json_schema"]
    name: NonEmptyString | None = Field(default=None, max_length=64)
    json_schema: JsonObject | None = Field(default=None, alias="schema")
    strict: bool = True

    @field_validator("json_schema", mode="before")
    @classmethod
    def schema_must_be_bounded_json(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_bounded_json_object(value, "structured-output schema")

    @model_validator(mode="after")
    def format_fields_are_consistent(self) -> StructuredOutputSpec:
        if self.type == "json_schema" and (
            self.name is None or self.json_schema is None
        ):
            raise ValueError("json_schema output requires a name and schema object")
        if self.type == "json_object" and (
            self.name is not None or self.json_schema is not None
        ):
            raise ValueError("json_object output does not accept a schema or name")
        return self


class ModelMessage(ManagedModel):
    role: ModelRole
    content: str = Field(max_length=MAX_MANAGED_PAYLOAD_BYTES)
    name: str | None = Field(default=None, max_length=256)
    tool_call_id: str | None = Field(default=None, max_length=256)
    tool_calls: tuple[ModelToolCall, ...] = Field(
        default=(), max_length=MAX_MODEL_TOOLS
    )


class GenerationParameters(ManagedModel):
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int | None = Field(default=None, gt=0)
    seed: int | None = None
    stop: tuple[str, ...] | None = Field(default=None, max_length=16)


class ModelToolDefinition(ManagedModel):
    name: NonEmptyString
    description: str = Field(default="", max_length=4096)
    parameters: JsonObject

    @field_validator("parameters", mode="before")
    @classmethod
    def parameters_must_be_bounded_json(cls, value: object) -> object:
        return _validate_bounded_json_object(value, "tool parameters")


class ModelRequest(ManagedModel):
    model: NonEmptyString
    messages: tuple[ModelMessage, ...] = Field(
        min_length=1, max_length=MAX_MODEL_MESSAGES
    )
    parameters: GenerationParameters = Field(default_factory=GenerationParameters)
    tools: tuple[ModelToolDefinition, ...] = Field(
        default=(), max_length=MAX_MODEL_TOOLS
    )
    response_format: StructuredOutputSpec | None = None

    @model_validator(mode="after")
    def request_must_be_bounded(self) -> ModelRequest:
        _validate_bounded_json_value(
            managed_model_request_payload(self), "model request"
        )
        return self


class TokenUsage(ManagedModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class ModelResponse(ManagedModel):
    content: str = Field(default="", max_length=MAX_MANAGED_PAYLOAD_BYTES)
    tool_calls: tuple[ModelToolCall, ...] = Field(
        default=(), max_length=MAX_MODEL_TOOLS
    )
    usage: TokenUsage | None = None
    provider_model_id: str | None = Field(default=None, min_length=1, max_length=256)
    provider_request_id: str | None = Field(default=None, max_length=256)
    finish_reason: str | None = Field(default=None, max_length=64)
    safety_blocked: bool = False
    provider_metadata: JsonObject = Field(default_factory=dict)

    @field_validator("finish_reason")
    @classmethod
    def finish_reason_is_safe(cls, value: str | None) -> str | None:
        if value is not None and any(ord(character) < 32 for character in value):
            raise ValueError("finish_reason must not contain control characters")
        return value

    @field_validator("provider_metadata", mode="before")
    @classmethod
    def metadata_must_be_safe_and_bounded(cls, value: object) -> object:
        metadata = _validate_bounded_json_object(value, "provider metadata")
        for key, item in metadata.items():
            if key not in SAFE_PROVIDER_METADATA_KEYS:
                raise ValueError("provider metadata contains an unsupported key")
            if item is not None and type(item) not in (str, int, float, bool):
                raise ValueError("provider metadata values must be scalar")
            if isinstance(item, str) and (
                len(item) > 256 or any(ord(character) < 32 for character in item)
            ):
                raise ValueError("provider metadata string is not safe bounded text")
        return metadata

    @model_validator(mode="after")
    def response_must_be_bounded(self) -> ModelResponse:
        _validate_bounded_json_value(
            managed_model_response_payload(self), "model response"
        )
        return self


class RetrievalRequest(ManagedModel):
    query: NonEmptyString = Field(max_length=MAX_MANAGED_PAYLOAD_BYTES)
    top_k: int = Field(default=5, gt=0, le=100)
    query_embedding: tuple[float, ...] | None = Field(
        default=None, min_length=1, max_length=MAX_EMBEDDING_DIMENSION
    )
    embedding_model: NonEmptyString | None = Field(default=None, max_length=256)
    metadata_filter: JsonObject | None = None

    @field_validator("query_embedding", mode="before")
    @classmethod
    def embedding_must_be_finite_numeric_sequence(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, (tuple, list)) or not value:
            raise ValueError("query_embedding must be a non-empty numeric sequence")
        if len(value) > MAX_EMBEDDING_DIMENSION:
            raise ValueError("query_embedding exceeds the maximum dimension")
        if any(type(item) not in (int, float) for item in value):
            raise ValueError("query_embedding must contain finite numeric values")
        if any(not math.isfinite(item) for item in value):
            raise ValueError("query_embedding must contain finite numeric values")
        return tuple(float(item) for item in value)

    @field_validator("metadata_filter", mode="before")
    @classmethod
    def filter_must_be_bounded_json(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_bounded_json_object(value, "retrieval metadata filter")

    @model_validator(mode="after")
    def embedding_model_requires_vector(self) -> RetrievalRequest:
        if self.embedding_model is not None and self.query_embedding is None:
            raise ValueError("embedding_model requires query_embedding")
        _validate_bounded_json_value(self.model_dump(mode="json"), "retrieval request")
        return self


class RetrievalDocument(ManagedModel):
    document_id: NonEmptyString
    content: str = Field(max_length=MAX_MANAGED_PAYLOAD_BYTES)
    metadata: JsonObject = Field(default_factory=dict)
    score: float | None = None
    raw_score: float | None = None
    score_semantics: Literal[
        "unspecified",
        "distance",
        "cosine_distance",
        "euclidean_distance",
        "squared_euclidean_distance",
        "similarity",
        "cosine_similarity",
        "dot_product",
        "overlap",
        "provider_native",
    ] = "unspecified"
    score_higher_is_better: bool | None = None
    version: str | None = None

    @field_validator("metadata", mode="before")
    @classmethod
    def metadata_must_be_json(cls, value: object) -> object:
        from pydantic import TypeAdapter

        validated = TypeAdapter(
            cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
        ).validate_python(value)
        return _validate_bounded_json_object(validated, "retrieval metadata")


class RetrievalResponse(ManagedModel):
    documents: tuple[RetrievalDocument, ...] = Field(max_length=MAX_RETRIEVAL_DOCUMENTS)
    injected_faults: tuple[str, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def response_must_be_bounded(self) -> RetrievalResponse:
        _validate_bounded_json_value(self.model_dump(mode="json"), "retrieval response")
        identifiers = [document.document_id for document in self.documents]
        if len(set(identifiers)) != len(identifiers) and (
            "duplicate_documents" not in self.injected_faults
        ):
            raise ValueError("retrieval response document IDs must be unique")
        return self


def to_json_object(value: object) -> JsonObject:
    """Validate a provider payload as a strict JSON object."""
    from pydantic import TypeAdapter

    return cast(
        JsonObject,
        TypeAdapter(
            cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
        ).validate_python(value),
    )


def managed_model_request_payload(request: ModelRequest) -> dict[str, object]:
    """Serialize a model request without changing legacy default-field shape."""
    payload = cast(dict[str, object], request.model_dump(mode="json"))
    if request.response_format is None:
        payload.pop("response_format", None)
    else:
        response_format = request.response_format.model_dump(mode="json", by_alias=True)
        payload["response_format"] = response_format
    messages = payload.get("messages")
    if isinstance(messages, list):
        for index, item in enumerate(messages):
            if not isinstance(item, dict):
                continue
            if not request.messages[index].tool_calls:
                item.pop("tool_calls", None)
                continue
            calls = item.get("tool_calls")
            if isinstance(calls, list):
                for call in calls:
                    if isinstance(call, dict):
                        if call.get("call_id") is None:
                            call.pop("call_id", None)
                        if not call.get("provider_metadata"):
                            call.pop("provider_metadata", None)
    return payload


def managed_model_response_payload(response: ModelResponse) -> dict[str, object]:
    """Keep old response fields stable while persisting observed new metadata."""
    payload = cast(
        dict[str, object], response.model_dump(mode="json", exclude_none=True)
    )
    if response.safety_blocked is False:
        payload.pop("safety_blocked", None)
    if not response.provider_metadata:
        payload.pop("provider_metadata", None)
    calls = payload.get("tool_calls")
    if isinstance(calls, list):
        for call in calls:
            if isinstance(call, dict) and not call.get("provider_metadata"):
                call.pop("provider_metadata", None)
    return payload


def _validate_bounded_json_object(value: object, label: str) -> JsonObject:
    from pydantic import TypeAdapter

    validated = TypeAdapter(
        cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
    ).validate_python(value)
    _validate_bounded_json_value(validated, label)
    return cast(JsonObject, validated)


def _validate_bounded_json_value(value: object, label: str) -> None:
    from agentrix.recording.canonical import canonicalize_json_value

    try:
        canonicalize_json_value(value, max_bytes=MAX_MANAGED_PAYLOAD_BYTES)
    except (TypeError, ValueError):
        raise ValueError(
            f"{label} exceeds the maximum size or is not strict JSON."
        ) from None
