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


class Fault(ScenarioModel):
    """A declarative fault rule; this model does not execute it."""

    tool: str = Field(min_length=1)
    occurrence: int = Field(gt=0)
    behavior: Literal[
        "timeout_before_execution", "timeout_after_commit", "error_response"
    ]

    @field_validator("tool")
    @classmethod
    def tool_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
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
        rules: dict[tuple[str, int], tuple[str, int]] = {}
        for index, fault in enumerate(self.faults):
            target = (fault.tool, fault.occurrence)
            previous = rules.get(target)
            if previous is not None and previous[0] != fault.behavior:
                raise ValueError(
                    "conflicting fault rules at "
                    f"simulation.faults[{previous[1]}] and "
                    f"simulation.faults[{index}] target "
                    f"{fault.tool!r} occurrence {fault.occurrence}"
                )
            rules[target] = (fault.behavior, index)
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


Assertion = Annotated[
    MaxToolEffectsAssertion | FinalStateAssertion,
    Field(discriminator="type"),
]


class ExecutionLimits(ScenarioModel):
    """Optional execution bounds for a local scenario run."""

    max_tool_calls: int | None = Field(default=None, gt=0)
    timeout_seconds: int | float | None = None

    @field_validator("max_tool_calls", mode="before")
    @classmethod
    def max_tool_calls_must_not_be_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("must be a positive integer when provided")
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
