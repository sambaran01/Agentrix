"""Strict, bounded request and response contracts for the local Studio API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentrix.evaluation.comparison import (
    ComparisonConfig,
    ComparisonTarget,
    ModelComparisonRun,
    VersionedPricingTable,
)
from agentrix.evaluation.datasets import ModelComparisonDataset
from agentrix.managed.models import RetrievalDocument, TokenUsage
from agentrix.rag.evaluation import (
    RagDatasetEvaluation,
    RagDatasetSample,
    RagJudgeResult,
)
from agentrix.runner.models import InvocationOutcome, RunStatus
from agentrix.scenarios.models import Fault, RetrievalFaultTransform

MAX_STUDIO_RAG_SAMPLES = 100
MAX_STUDIO_COMPARISON_CALLS = 100


class StudioContract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class ScenarioListItem(StudioContract):
    scenario_id: str = Field(min_length=1, max_length=128)
    agent_id: str = Field(min_length=1, max_length=128)
    schema_version: int = Field(gt=0)
    fault_count: int = Field(ge=0, le=32)
    assertion_count: int = Field(ge=1, le=100)


class ScenarioPage(StudioContract):
    items: tuple[ScenarioListItem, ...] = Field(max_length=100)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0, le=1_000_000)
    total: int = Field(ge=0, le=256)


class AgentPage(StudioContract):
    items: tuple[str, ...] = Field(max_length=1024)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0, le=1_000_000)
    total: int = Field(ge=0, le=1024)


class ScenarioValidateRequest(StudioContract):
    scenario_id: str = Field(min_length=1, max_length=128)

    @field_validator("scenario_id")
    @classmethod
    def identifier_is_slug(cls, value: str) -> str:
        if not value.isascii() or not value.replace("-", "").isalnum():
            raise ValueError("scenario_id must be an ASCII identifier")
        return value


class ScenarioValidationResponse(StudioContract):
    valid: Literal[True] = True
    item: ScenarioListItem


class ScenarioFaultSummary(StudioContract):
    target_type: Literal["tool", "model", "retriever"]
    target: str = Field(min_length=1, max_length=256)
    occurrence: int = Field(gt=0)
    behavior: str = Field(min_length=1, max_length=64)
    transforms: tuple[RetrievalFaultTransform, ...] = Field(max_length=8)
    seed: int = Field(ge=-(2**63), le=2**63 - 1)
    latency_ms: int = Field(ge=0, le=30_000)


class ScenarioExecutionLimits(StudioContract):
    max_tool_calls: int | None = Field(default=None, gt=0)
    max_model_calls: int | None = Field(default=None, gt=0)
    max_retrieval_calls: int | None = Field(default=None, gt=0)
    timeout_seconds: float | None = Field(default=None, gt=0, le=86_400)


class ScenarioDetail(StudioContract):
    item: ScenarioListItem
    faults: tuple[ScenarioFaultSummary, ...] = Field(max_length=32)
    assertion_types: tuple[str, ...] = Field(min_length=1, max_length=100)
    limits: ScenarioExecutionLimits


class RunRequest(StudioContract):
    scenario_id: str = Field(min_length=1, max_length=128)
    faults: tuple[Fault, ...] | None = Field(default=None, max_length=32)

    @field_validator("scenario_id")
    @classmethod
    def identifier_is_slug(cls, value: str) -> str:
        if not value.isascii() or not value.replace("-", "").isalnum():
            raise ValueError("scenario_id must be an ASCII identifier")
        return value


class AssertionSummary(StudioContract):
    assertion_type: str = Field(min_length=1, max_length=64)
    passed: bool
    evidence_count: int = Field(ge=0, le=100_000)


class RunSummary(StudioContract):
    run_id: str = Field(min_length=36, max_length=36)
    scenario_id: str = Field(min_length=1, max_length=128)
    status: RunStatus
    invocation_outcome: InvocationOutcome
    duration_seconds: float = Field(ge=0, le=86_400)
    assertions: tuple[AssertionSummary, ...] = Field(max_length=100)
    effect_count: int = Field(ge=0, le=100_000)
    recording_id: str | None = Field(default=None, min_length=36, max_length=36)
    error_code: str | None = Field(default=None, max_length=64)


class RunResultResponse(StudioContract):
    result: RunSummary


class CampaignRateLimitSummary(StudioContract):
    requests_attempted: int = Field(ge=0)
    requests_completed: int = Field(ge=0)
    requests_failed: int = Field(ge=0)
    requests_throttled: int = Field(ge=0)
    estimated_tokens: dict[str, int] = Field(default_factory=dict)
    observed_tokens: dict[str, int | None] = Field(default_factory=dict)
    mean_latency_ms: float | None = Field(default=None, ge=0)
    campaign_budget_consumed: dict[str, int] = Field(default_factory=dict)
    remaining_local_campaign_budget: dict[str, int] = Field(default_factory=dict)
    account_quota_is_estimate: bool = True
    provider_reported_remaining: dict[str, int | None] = Field(default_factory=dict)
    cooldown_until: float | None = None
    daily_quota_exhausted_until: float | None = None
    headers: dict[str, str | int | float | None] = Field(default_factory=dict)


class ProviderSummary(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    adapter: str = Field(min_length=1, max_length=64)
    model_ids: tuple[str, ...] = Field(max_length=64)
    tool_calls: bool
    model_listing: bool
    supports_seed: bool
    configured: bool
    secret_configured: bool
    live_calls_enabled: bool
    health_status: Literal["not_checked", "available", "unavailable"]
    endpoint_status: Literal[
        "not_checked", "reachable", "unreachable", "unsupported"
    ] = "not_checked"
    system_instructions: bool = False
    multi_turn: bool = False
    structured_outputs: bool = False
    embeddings: bool = False
    conditional_capabilities: tuple[str, ...] = Field(default=(), max_length=16)
    embedding_profile: str | None = Field(default=None, max_length=256)
    embedding_model_id: str | None = Field(default=None, max_length=256)
    embedding_dimensions: int | None = Field(default=None, ge=1, le=65_536)
    aws_region: str | None = Field(default=None, max_length=64)
    auth_mode: Literal["legacy", "api_key", "iam", "aws_profile"] | None = None
    credentials_configured: bool | None = None
    inference_profile_configured: bool | None = None
    invocation_apis: (
        tuple[Literal["converse", "converse_stream", "invoke_model"], ...] | None
    ) = Field(default=None, max_length=3)
    endpoint_check: bool | None = None
    streaming: bool | None = None
    converse: bool | None = None
    converse_stream: bool | None = None
    invoke_model: bool | None = None
    last_success_at: str | None = Field(default=None, max_length=64)
    last_error_at: str | None = Field(default=None, max_length=64)
    last_error_code: str | None = Field(default=None, max_length=64)
    campaign_rate_limits: CampaignRateLimitSummary | None = None


class ProviderPage(StudioContract):
    items: tuple[ProviderSummary, ...] = Field(max_length=64)


class ProviderHealthResult(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    status: Literal["available", "unavailable"]
    installed_model_ids: tuple[str, ...] = Field(max_length=64)
    configured_model_available: bool | None
    duration_ms: float = Field(ge=0, le=300_000)
    verification_level: Literal[
        "configured",
        "reachable",
        "authenticated",
        "model_available",
        "inference_verified",
    ] = "configured"
    checked_at: str | None = Field(default=None, max_length=64)
    error_code: str | None = Field(default=None, max_length=64)
    provider_http_status: int | None = Field(default=None, ge=100, le=599)
    endpoint_reachable: bool | None = None
    region_available: bool | None = None
    entitlement_available: bool | None = None
    model_authorized: bool | None = None
    agreement_status: str | None = Field(default=None, max_length=64)


class ProviderTestRequest(StudioContract):
    model_id: str = Field(min_length=1, max_length=256)

    @field_validator("model_id")
    @classmethod
    def model_id_is_bounded(cls, value: str) -> str:
        if not value.strip() or any(ord(character) < 32 for character in value):
            raise ValueError("model_id must be non-blank bounded text")
        return value


class ProviderTestResult(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    status: Literal["available"] = "available"
    duration_ms: float = Field(ge=0, le=300_000)
    usage: TokenUsage | None


class StudioHealth(StudioContract):
    status: Literal["ready"] = "ready"
    api_version: Literal[1] = 1
    scenario_count: int = Field(ge=0, le=256)
    agent_count: int = Field(ge=0, le=1024)
    provider_count: int = Field(ge=0, le=64)


class RagEvaluationRequest(StudioContract):
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str = Field(min_length=1, max_length=128)
    k: int = Field(ge=1, le=10_000)
    samples: tuple[RagDatasetSample, ...] = Field(
        min_length=1, max_length=MAX_STUDIO_RAG_SAMPLES
    )


class RagEvaluationResult(StudioContract):
    artifact_id: str = Field(min_length=36, max_length=36)
    artifact_schema_version: Literal[1] = 1
    result: RagDatasetEvaluation


class GroundednessEvaluationRequest(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=16_000)
    candidate_answer: str = Field(min_length=1, max_length=16_000)
    evidence: tuple[RetrievalDocument, ...] = Field(min_length=1, max_length=16)

    @field_validator(
        "provider_id", "model_id", "dataset_id", "dataset_version", "corpus_version"
    )
    @classmethod
    def provenance_is_bounded(cls, value: str) -> str:
        if not value.strip() or any(ord(character) < 32 for character in value):
            raise ValueError("provenance identifiers must be non-blank bounded text")
        return value

    @model_validator(mode="after")
    def judge_input_is_bounded(self) -> GroundednessEvaluationRequest:
        evidence_size = len(self.query.encode("utf-8")) + len(
            self.candidate_answer.encode("utf-8")
        )
        for document in self.evidence:
            evidence_size += len(document.document_id.encode("utf-8"))
            evidence_size += len(document.content.encode("utf-8"))
        if evidence_size > 48 * 1024:
            raise ValueError("groundedness evidence exceeds its byte limit")
        return self


class GroundednessEvaluationResult(StudioContract):
    artifact_id: str = Field(min_length=36, max_length=36)
    artifact_schema_version: Literal[1] = 1
    result: RagJudgeResult


class ModelComparisonRequest(StudioContract):
    dataset: ModelComparisonDataset
    targets: tuple[ComparisonTarget, ...] = Field(min_length=1, max_length=8)
    config: ComparisonConfig = Field(default_factory=ComparisonConfig)
    pricing: VersionedPricingTable | None = None

    def expected_call_count(self) -> int:
        return len(self.dataset.samples) * self.config.trials * len(self.targets)


class ModelComparisonResult(StudioContract):
    artifact_id: str = Field(min_length=36, max_length=36)
    artifact_schema_version: Literal[1] = 1
    comparison: ModelComparisonRun


class ErrorBody(StudioContract):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=256)


class ErrorResponse(StudioContract):
    error: ErrorBody
