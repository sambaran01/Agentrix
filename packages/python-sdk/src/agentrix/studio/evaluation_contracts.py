"""Bounded HTTP contracts for the persisted Evaluation Lab."""

from __future__ import annotations

import math
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from agentrix.managed.models import GenerationParameters
from agentrix.studio.contracts import StudioContract
from agentrix.studio.evaluation_schema import SchemaDefinitionError, validate_schema


class EvaluationCase(StudioContract):
    case_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    input: dict[str, Any]
    expected_output: Any | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DatasetCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)
    cases: tuple[EvaluationCase, ...] = Field(
        min_length=1, max_length=500, strict=False
    )

    @field_validator("cases")
    @classmethod
    def unique_case_ids(
        cls, value: tuple[EvaluationCase, ...]
    ) -> tuple[EvaluationCase, ...]:
        if len({item.case_id for item in value}) != len(value):
            raise ValueError("case IDs must be unique")
        return value


class DatasetVersionCreate(StudioContract):
    cases: tuple[EvaluationCase, ...] = Field(
        min_length=1, max_length=500, strict=False
    )

    @field_validator("cases")
    @classmethod
    def unique_case_ids(
        cls, value: tuple[EvaluationCase, ...]
    ) -> tuple[EvaluationCase, ...]:
        if len({item.case_id for item in value}) != len(value):
            raise ValueError("case IDs must be unique")
        return value


class EvaluationJobCreate(StudioContract):
    dataset_id: str
    dataset_version: int = Field(ge=1)
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    prompt_template: str = Field(min_length=1, max_length=16000)
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=32)
    concurrency: int = Field(default=1, ge=1, le=8)
    timeout_seconds: float = Field(default=60, ge=1, le=300)
    acknowledge_provider_data_sharing: bool

    @field_validator("dataset_id")
    @classmethod
    def dataset_id_is_uuid(cls, value: str) -> str:
        return str(UUID(value))

    @field_validator("parameters")
    @classmethod
    def generation_parameters_are_valid(cls, value: dict[str, Any]) -> dict[str, Any]:
        GenerationParameters.model_validate(value, strict=True)
        return value


class RubricCriterion(StudioContract):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=120)
    weight: float = Field(gt=0, le=1)
    min_score: float = Field(ge=0, le=100)
    max_score: float = Field(ge=0, le=100)
    instructions: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def score_range_is_ordered(self) -> RubricCriterion:
        if (
            not math.isfinite(self.weight)
            or not math.isfinite(self.min_score)
            or not math.isfinite(self.max_score)
            or self.min_score >= self.max_score
        ):
            raise ValueError(
                "criterion weight and score bounds must be finite and ordered"
            )
        return self


class RubricCreate(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)
    criteria: tuple[RubricCriterion, ...] = Field(
        min_length=1, max_length=32, strict=False
    )
    pass_threshold: float = Field(ge=0, le=100)
    judge_instructions: str = Field(min_length=1, max_length=8000)
    require_evidence: bool = True
    expected_json_schema: dict[str, Any] | None = None

    @field_validator("expected_json_schema")
    @classmethod
    def expected_schema_is_supported(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if value is not None:
            try:
                validate_schema(value)
            except SchemaDefinitionError as error:
                raise ValueError("invalid expected JSON schema") from error
        return value

    @model_validator(mode="after")
    def criteria_are_unique_and_weighted(self) -> RubricCreate:
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("criterion IDs must be unique")
        if abs(sum(item.weight for item in self.criteria) - 1.0) > 0.001:
            raise ValueError("criterion weights must sum to one")
        return self


class JudgeCreate(StudioContract):
    job_id: str
    rubric_id: str
    rubric_version: int = Field(ge=1)
    case_id: str | None = Field(default=None, max_length=128)
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    repetitions: int = Field(default=1, ge=1, le=5)
    acknowledge_provider_data_sharing: bool

    @field_validator("job_id", "rubric_id")
    @classmethod
    def ids_are_uuids(cls, value: str) -> str:
        return str(UUID(value))


class RagJudgeCreate(StudioContract):
    run_id: str
    rubric_id: str
    rubric_version: int = Field(ge=1)
    relevant_chunk_ids: tuple[str, ...] | None = Field(
        default=None, max_length=100, strict=False
    )
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    acknowledge_provider_data_sharing: bool

    @field_validator("run_id", "rubric_id")
    @classmethod
    def ids_are_uuids(cls, value: str) -> str:
        return str(UUID(value))

    @field_validator("relevant_chunk_ids")
    @classmethod
    def relevant_chunk_ids_are_bounded(
        cls, value: tuple[str, ...] | None
    ) -> tuple[str, ...] | None:
        if value is not None and (
            len(set(value)) != len(value)
            or any(not item.strip() or len(item) > 128 for item in value)
        ):
            raise ValueError("relevant chunk IDs must be unique bounded text")
        return value


class PairwiseCreate(StudioContract):
    job_a_id: str
    job_b_id: str
    rubric_id: str
    rubric_version: int = Field(ge=1)
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    repetitions: int = Field(default=1, ge=1, le=5)
    acknowledge_provider_data_sharing: bool

    @field_validator("job_a_id", "job_b_id", "rubric_id")
    @classmethod
    def ids_are_uuids(cls, value: str) -> str:
        return str(UUID(value))


class CompareRequest(StudioContract):
    job_ids: tuple[str, ...] = Field(min_length=2, max_length=8, strict=False)

    @field_validator("job_ids")
    @classmethod
    def unique_jobs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("job IDs must be unique")
        return value


EvaluationStatus = Literal[
    "QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN"
]
