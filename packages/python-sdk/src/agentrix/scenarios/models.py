"""Strict, versioned scenario contracts."""

import math
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)
type JsonObject = dict[str, JsonValue]


class ScenarioModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _validate_json_value(value: object, path: str, active: set[int]) -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"{path} must contain finite JSON numbers")
        return
    if isinstance(value, list):
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} must not contain cyclic YAML aliases")
        active.add(identity)
        try:
            for index, item in enumerate(value):
                _validate_json_value(item, f"{path}[{index}]", active)
        finally:
            active.remove(identity)
        return
    if isinstance(value, dict):
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} must not contain cyclic YAML aliases")
        active.add(identity)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ValueError(f"{path} must use string keys for JSON objects")
                _validate_json_value(item, f"{path}.{key}", active)
        finally:
            active.remove(identity)
        return
    raise ValueError(f"{path} must contain JSON-compatible values")


def _validate_json_object(value: object, path: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a JSON object")
    _validate_json_value(value, path, set())


type AgentReference = Annotated[str, StringConstraints(min_length=1)]
type RetrievalFaultTransform = Literal[
    "empty_results",
    "partial_results",
    "duplicate_documents",
    "irrelevant_document_injection",
    "contradictory_document_injection",
    "score_perturbation",
    "result_reordering",
    "metadata_omission",
    "missing_citation_identifiers",
    "truncated_document_content",
    "embedding_dimension_mismatch",
]


class Fault(ScenarioModel):
    """A run-local fault target; legacy `tool` declarations remain supported."""

    tool: str | None = Field(default=None, min_length=1)
    target_type: Literal["tool", "model", "retriever"] = "tool"
    target: str | None = Field(default=None, min_length=1)
    occurrence: int = Field(gt=0)
    behavior: Literal[
        "timeout_before_execution",
        "timeout_after_commit",
        "error_response",
        "provider_timeout",
        "provider_error",
        "provider_unavailable",
        "partial_provider_response",
        "retry_exhaustion",
        "context_overflow",
        "rate_limit",
        "malformed_output",
        "empty_response",
        "invalid_tool_call",
        "invalid_tool_arguments",
        "retrieval_timeout",
        "empty_results",
        "partial_results",
        "stale_document",
        "malformed_response",
        "backend_error",
        "connection_failure",
        "increased_latency",
        "duplicate_documents",
        "irrelevant_document_injection",
        "contradictory_document_injection",
        "score_perturbation",
        "result_reordering",
        "metadata_omission",
        "missing_citation_identifiers",
        "truncated_document_content",
        "embedding_dimension_mismatch",
    ]
    transforms: list[RetrievalFaultTransform] = Field(
        default_factory=list, max_length=8
    )
    seed: int = Field(default=0, ge=-(2**63), le=2**63 - 1)
    latency_ms: int = Field(default=100, ge=0, le=30_000)

    @field_validator("tool", "target")
    @classmethod
    def target_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def target_and_behavior_must_match(self) -> "Fault":
        if (self.tool is None) == (self.target is None):
            raise ValueError("provide exactly one of legacy 'tool' or 'target'")
        if self.target_type != "tool" and (
            self.tool is not None or self.target is None
        ):
            raise ValueError(
                "model and retriever faults require 'target' and target_type"
            )
        allowed = {
            "tool": {
                "timeout_before_execution",
                "timeout_after_commit",
                "error_response",
                "invalid_tool_call",
                "invalid_tool_arguments",
            },
            "model": {
                "provider_timeout",
                "provider_error",
                "provider_unavailable",
                "partial_provider_response",
                "retry_exhaustion",
                "context_overflow",
                "rate_limit",
                "malformed_output",
                "empty_response",
            },
            "retriever": {
                "retrieval_timeout",
                "empty_results",
                "partial_results",
                "stale_document",
                "malformed_response",
                "backend_error",
                "connection_failure",
                "increased_latency",
                "duplicate_documents",
                "irrelevant_document_injection",
                "contradictory_document_injection",
                "score_perturbation",
                "result_reordering",
                "metadata_omission",
                "missing_citation_identifiers",
                "truncated_document_content",
                "embedding_dimension_mismatch",
            },
        }
        if self.behavior not in allowed[self.target_type]:
            raise ValueError("fault behavior is not supported for this target_type")
        if (self.transforms or self.seed != 0 or self.latency_ms != 100) and (
            self.target_type != "retriever"
        ):
            raise ValueError("retrieval fault options require target_type 'retriever'")
        if self.transforms and self.behavior not in allowed["retriever"]:
            raise ValueError("retrieval transformations require a retriever fault")
        if len(set(self.transforms)) != len(self.transforms):
            raise ValueError("retrieval fault transformations must be unique")
        if self.behavior in self.transforms:
            raise ValueError(
                "retrieval fault behavior must not be repeated as a transformation"
            )
        return self

    @property
    def identifier(self) -> str:
        value = self.tool if self.tool is not None else self.target
        if value is None:
            raise ValueError("fault target is missing")
        return value


class Simulation(ScenarioModel):
    """Initial JSON state and declared fault rules."""

    initial_state: JsonObject
    faults: list[Fault] = Field(default_factory=list)

    @field_validator("initial_state", mode="before")
    @classmethod
    def initial_state_must_be_json(cls, value: object) -> object:
        _validate_json_object(value, "initial_state")
        return value

    @model_validator(mode="after")
    def fault_targets_must_not_conflict(self) -> "Simulation":
        rules: dict[tuple[str, str, int], tuple[object, int]] = {}
        for index, fault in enumerate(self.faults):
            target = (fault.target_type, fault.identifier, fault.occurrence)
            definition = (
                fault.behavior,
                tuple(fault.transforms),
                fault.seed,
                fault.latency_ms,
            )
            previous = rules.get(target)
            if previous is not None and previous[0] != definition:
                raise ValueError(
                    "conflicting fault rules at "
                    f"simulation.faults[{previous[1]}] and "
                    f"simulation.faults[{index}] target "
                    f"{fault.target_type} {fault.identifier!r} "
                    f"occurrence {fault.occurrence}"
                )
            rules[target] = (definition, index)
        return self


class MaxToolEffectsAssertion(ScenarioModel):
    """Upper bound for committed effects from a tool."""

    type: Literal["max_tool_effects"]
    tool: str = Field(min_length=1)
    max: int = Field(ge=0)

    @field_validator("tool")
    @classmethod
    def tool_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class FinalStateAssertion(ScenarioModel):
    """Expected JSON value at a non-empty state path."""

    type: Literal["final_state"]
    path: list[str] = Field(min_length=1)
    equals: JsonValue

    @field_validator("equals", mode="before")
    @classmethod
    def expected_value_must_be_json(cls, value: object) -> object:
        _validate_json_value(value, "assertions.equals", set())
        return value


class FinalOutputAssertion(ScenarioModel):
    """Compare a JSON path in the agent's structured output."""

    type: Literal["final_output"]
    path: list[str] = Field(min_length=1)
    equals: JsonValue

    @field_validator("equals", mode="before")
    @classmethod
    def expected_value_must_be_json(cls, value: object) -> object:
        _validate_json_value(value, "assertions.equals", set())
        return value


class CitationsSupportedAssertion(ScenarioModel):
    """Ensure reported citation IDs came from this run's retrieval results."""

    type: Literal["citations_supported"]
    path: list[str] = Field(min_length=1)
    require_citation: bool = False

    @field_validator("path")
    @classmethod
    def path_segments_must_not_be_blank(cls, value: list[str]) -> list[str]:
        if any(not segment.strip() for segment in value):
            raise ValueError("path segments must not be blank")
        return value


Assertion = Annotated[
    MaxToolEffectsAssertion
    | FinalStateAssertion
    | FinalOutputAssertion
    | CitationsSupportedAssertion,
    Field(discriminator="type"),
]


class ExecutionLimits(ScenarioModel):
    """Optional execution bounds for a local scenario run."""

    max_tool_calls: int | None = Field(default=None, gt=0)
    max_model_calls: int | None = Field(default=None, gt=0)
    max_retrieval_calls: int | None = Field(default=None, gt=0)
    timeout_seconds: int | float | None = None

    @field_validator("max_tool_calls", mode="before")
    @classmethod
    def max_tool_calls_must_not_be_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("must be a positive integer when provided")
        return value

    @field_validator("max_model_calls", "max_retrieval_calls", mode="before")
    @classmethod
    def managed_limits_must_be_positive_when_set(cls, value: object) -> object:
        if value is None:
            return None
        return value

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def timeout_must_be_positive_and_finite(cls, value: object) -> object:
        if value is None:
            raise ValueError("must be a positive finite number when provided")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a positive finite number")
        if not math.isfinite(value) or value <= 0:
            raise ValueError("must be a positive finite number")
        return value


class Scenario(ScenarioModel):
    """Validated scenario schema version 1."""

    schema_version: Literal[1]
    id: str = Field(min_length=1, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    agent: AgentReference
    input: JsonObject
    simulation: Simulation
    assertions: list[Assertion] = Field(min_length=1)
    limits: ExecutionLimits = Field(default_factory=ExecutionLimits)

    @field_validator("agent")
    @classmethod
    def agent_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("input", mode="before")
    @classmethod
    def input_must_be_json(cls, value: object) -> object:
        _validate_json_object(value, "input")
        return value
