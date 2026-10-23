"""Strict provider-neutral model and retrieval payloads."""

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
MAX_MODEL_MESSAGES = 128
MAX_MODEL_TOOLS = 32
MAX_RETRIEVAL_DOCUMENTS = 100


class ManagedModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class ModelMessage(ManagedModel):
    role: ModelRole
    content: str = Field(max_length=MAX_MANAGED_PAYLOAD_BYTES)
    name: str | None = Field(default=None, max_length=256)
    tool_call_id: str | None = Field(default=None, max_length=256)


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

    @model_validator(mode="after")
    def request_must_be_bounded(self) -> "ModelRequest":
        _validate_bounded_json_value(self.model_dump(mode="json"), "model request")
        return self


class ModelToolCall(ManagedModel):
    call_id: NonEmptyString
    name: NonEmptyString
    arguments: JsonObject

    @field_validator("arguments", mode="before")
    @classmethod
    def arguments_must_be_json(cls, value: object) -> object:
        from pydantic import TypeAdapter

        validated = TypeAdapter(
            cast(Any, JsonObject), config=ConfigDict(strict=True, allow_inf_nan=False)
        ).validate_python(value)
        return _validate_bounded_json_object(validated, "tool-call arguments")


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
    provider_request_id: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def response_must_be_bounded(self) -> "ModelResponse":
        _validate_bounded_json_value(self.model_dump(mode="json"), "model response")
        return self


class RetrievalRequest(ManagedModel):
    query: NonEmptyString
    top_k: int = Field(default=5, gt=0, le=100)


class RetrievalDocument(ManagedModel):
    document_id: NonEmptyString
    content: str = Field(max_length=MAX_MANAGED_PAYLOAD_BYTES)
    metadata: JsonObject = Field(default_factory=dict)
    score: float | None = None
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

    @model_validator(mode="after")
    def response_must_be_bounded(self) -> "RetrievalResponse":
        _validate_bounded_json_value(self.model_dump(mode="json"), "retrieval response")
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
