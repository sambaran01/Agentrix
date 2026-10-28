"""Bounded, deterministic multi-model comparisons over explicit local datasets."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal, NoReturn
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.evaluation.datasets import (
    MAX_COMPARISON_DATASET_BYTES,
    MAX_COMPARISON_DATASET_SAMPLES,
    ComparisonSample,
    ModelComparisonDataset,
)
from agentrix.managed.errors import (
    MalformedModelResponseError,
    ManagedCallError,
    ModelProviderError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    to_json_object,
)
from agentrix.managed.providers import ModelProvider, ModelProviderRegistry
from agentrix.rag.evaluation import (
    AnswerEvaluationResult,
    RagDatasetSample,
    RagMetricAggregate,
    evaluate_answer,
    evaluate_rag_dataset,
)
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonObject

MAX_COMPARISON_TARGETS = 8
MAX_COMPARISON_TRIALS = 10
MAX_COMPARISON_PROVIDER_CALLS = 1_000
MAX_COMPARISON_RESPONSE_BYTES = 256 * 1024
MAX_COMPARISON_TOKEN_COUNT = 1_000_000_000_000
MAX_COMPARISON_RATE_PER_MILLION = 1_000_000.0
MAX_COMPARISON_RESULT_BYTES = 1024 * 1024

type ComparisonFailureCategory = Literal[
    "provider_configuration",
    "provider_timeout",
    "provider_rate_limit",
    "provider_connection",
    "provider_model_not_found",
    "malformed_model_response",
    "provider_error",
    "timeout",
    "malformed_response",
    "cancelled",
]
type ComparisonOutcomeStatus = Literal["COMPLETED", "PROVIDER_ERROR", "CANCELLED"]
type ComparisonStatus = Literal["COMPLETE", "PARTIAL"]
type AggregateStatus = Literal["AVAILABLE", "UNAVAILABLE"]
type UsageStatus = Literal["AVAILABLE", "PARTIAL", "UNAVAILABLE"]
type CostStatus = Literal["AVAILABLE", "PARTIAL", "UNAVAILABLE"]
type AggregateKind = Literal["rate", "latency_ms"]


class ComparisonModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


def _require_identity(value: str, field: str, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.encode("utf-8")) > limit
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} must be non-blank bounded text")
    return value


class ComparisonTarget(ComparisonModel):
    """One explicitly registered provider and model to compare."""

    provider_id: str = Field(min_length=1, max_length=128)
    model_id: str = Field(min_length=1, max_length=256)
    supports_seed: bool = False

    @model_validator(mode="after")
    def identity_is_bounded(self) -> ComparisonTarget:
        _require_identity(self.provider_id, "provider_id", 128)
        _require_identity(self.model_id, "model_id", 256)
        return self


class ComparisonConfig(ComparisonModel):
    """Fixed bounded generation and repetition settings shared across targets."""

    trials: int = Field(default=1, ge=1, le=MAX_COMPARISON_TRIALS)
    base_seed: int = Field(default=0, ge=0, le=2**31 - 1)
    request_timeout_seconds: float = Field(default=30.0, ge=0.1, le=120.0)
    generation_parameters: GenerationParameters = Field(
        default_factory=lambda: GenerationParameters(max_tokens=256)
    )

    @model_validator(mode="after")
    def output_is_bounded(self) -> ComparisonConfig:
        if self.generation_parameters.max_tokens is None:
            raise ValueError("model comparison requires an explicit max_tokens limit")
        if self.generation_parameters.max_tokens > 8192:
            raise ValueError("model comparison max_tokens must not exceed 8192")
        if self.generation_parameters.seed is not None:
            raise ValueError("comparison seeds are configured through base_seed")
        if not math.isfinite(self.request_timeout_seconds):
            raise ValueError("request timeout must be finite")
        return self


class ComparisonConfigSummary(ComparisonModel):
    """Artifact-safe config evidence with no caller-provided stop text."""

    trials: int = Field(ge=1, le=MAX_COMPARISON_TRIALS)
    base_seed: int = Field(ge=0, le=2**31 - 1)
    request_timeout_seconds: float = Field(ge=0.1, le=120.0)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int = Field(ge=1, le=8192)
    stop_sequences_configured: bool


class PricingEntry(ComparisonModel):
    provider_id: str = Field(min_length=1, max_length=128)
    model_id: str = Field(min_length=1, max_length=256)
    input_usd_per_million_tokens: float = Field(
        ge=0, le=MAX_COMPARISON_RATE_PER_MILLION
    )
    output_usd_per_million_tokens: float = Field(
        ge=0, le=MAX_COMPARISON_RATE_PER_MILLION
    )

    @model_validator(mode="after")
    def identity_is_bounded(self) -> PricingEntry:
        _require_identity(self.provider_id, "provider_id", 128)
        _require_identity(self.model_id, "model_id", 256)
        return self


class VersionedPricingTable(ComparisonModel):
    """Explicit prices supplied by the operator; no built-in prices are inferred."""

    source_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    entries: tuple[PricingEntry, ...] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def price_keys_are_unique(self) -> VersionedPricingTable:
        _require_identity(self.source_id, "pricing source", 128)
        _require_identity(self.version, "pricing version", 64)
        keys = [(entry.provider_id, entry.model_id) for entry in self.entries]
        if len(set(keys)) != len(keys):
            raise ValueError("pricing entries must have unique provider/model keys")
        return self


class ComparisonMeasure(ComparisonModel):
    status: AggregateStatus
    kind: AggregateKind
    sample_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    unavailable_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    mean: float | None = Field(default=None, allow_inf_nan=False)
    p50: float | None = Field(default=None, allow_inf_nan=False)
    p95: float | None = Field(default=None, allow_inf_nan=False)
    p99: float | None = Field(default=None, allow_inf_nan=False)

    @model_validator(mode="after")
    def values_match_availability(self) -> ComparisonMeasure:
        values = (self.mean, self.p50, self.p95, self.p99)
        if self.status == "AVAILABLE":
            if self.sample_count == 0 or any(value is None for value in values):
                raise ValueError("available aggregate requires observations")
        elif self.sample_count != 0 or any(value is not None for value in values):
            raise ValueError("unavailable aggregate cannot contain values")
        if self.sample_count + self.unavailable_count > MAX_COMPARISON_PROVIDER_CALLS:
            raise ValueError("aggregate counts exceed the comparison limit")
        cap = 1.0 if self.kind == "rate" else 86_400_000.0
        concrete = tuple(value for value in values if value is not None)
        if any(not 0 <= value <= cap for value in concrete):
            raise ValueError("aggregate value is outside its configured range")
        if (self.p50 is not None and self.p95 is not None and self.p50 > self.p95) or (
            self.p95 is not None and self.p99 is not None and self.p95 > self.p99
        ):
            raise ValueError("aggregate percentiles must be ordered")
        return self


class TokenUsageAggregate(ComparisonModel):
    status: UsageStatus
    observed_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    unavailable_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def counts_match_status(self) -> TokenUsageAggregate:
        token_values = (self.input_tokens, self.output_tokens, self.total_tokens)
        if self.status == "UNAVAILABLE":
            if (
                self.observed_call_count
                or any(value is not None for value in token_values)
                or self.unavailable_call_count == 0
            ):
                raise ValueError("unavailable usage cannot contain token counts")
        elif self.observed_call_count == 0 or any(
            value is None for value in token_values
        ):
            raise ValueError("observed usage requires token counts")
        if self.status == "AVAILABLE" and self.unavailable_call_count:
            raise ValueError("available usage cannot have missing calls")
        if self.status == "PARTIAL" and (
            not self.unavailable_call_count or not self.observed_call_count
        ):
            raise ValueError("partial usage requires observed and missing calls")
        return self


class CostEstimate(ComparisonModel):
    status: CostStatus
    pricing_source_id: str | None = Field(default=None, max_length=128)
    pricing_version: str | None = Field(default=None, max_length=64)
    priced_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    unavailable_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    known_estimated_total_usd: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def values_match_status(self) -> CostEstimate:
        if self.priced_call_count == 0:
            if (
                self.status != "UNAVAILABLE"
                or self.known_estimated_total_usd is not None
            ):
                raise ValueError("cost without priced calls must be unavailable")
        elif self.known_estimated_total_usd is None or self.status == "UNAVAILABLE":
            raise ValueError("priced calls require an explicit cost total")
        if (self.pricing_source_id is None) != (self.pricing_version is None):
            raise ValueError("pricing source and version must be paired")
        if self.status == "AVAILABLE" and self.unavailable_call_count:
            raise ValueError("complete cost estimates cannot have unavailable calls")
        if self.status == "PARTIAL" and not self.unavailable_call_count:
            raise ValueError("partial cost estimates require unavailable calls")
        return self


class RagComparisonCaseMetrics(ComparisonModel):
    """One sample's deterministic RAG evidence; it is not semantic groundedness."""

    evaluator_version: Literal["rag-dataset-v1"] = "rag-dataset-v1"
    k: int = Field(ge=1, le=100)
    retrieval_status: AggregateStatus
    recall_at_k: float | None = Field(default=None, ge=0, le=1)
    precision_at_k: float | None = Field(default=None, ge=0, le=1)
    hit_rate_at_k: float | None = Field(default=None, ge=0, le=1)
    mean_reciprocal_rank: float | None = Field(default=None, ge=0, le=1)
    ndcg_at_k: float | None = Field(default=None, ge=0, le=1)
    retrieval_latency_ms: float | None = Field(default=None, ge=0, le=86_400_000)
    answer_passed: bool | None = None
    citation_valid: bool | None = None

    @model_validator(mode="after")
    def values_match_retrieval_status(self) -> RagComparisonCaseMetrics:
        retrieval_values = (
            self.recall_at_k,
            self.precision_at_k,
            self.hit_rate_at_k,
            self.mean_reciprocal_rank,
            self.ndcg_at_k,
        )
        if self.retrieval_status == "UNAVAILABLE" and any(
            value is not None for value in retrieval_values
        ):
            raise ValueError("unavailable RAG retrieval metrics cannot contain values")
        if self.retrieval_status == "AVAILABLE" and all(
            value is None for value in retrieval_values
        ):
            raise ValueError("available RAG retrieval metrics require evidence")
        return self


class ComparisonSampleResult(ComparisonModel):
    sample_id_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    trial_index: int = Field(ge=1, le=MAX_COMPARISON_TRIALS)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    outcome_status: ComparisonOutcomeStatus
    failure_category: ComparisonFailureCategory | None = None
    response_sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    provider_model_id: str | None = Field(default=None, max_length=256)
    latency_ms: float | None = Field(default=None, ge=0, le=86_400_000)
    usage_status: Literal["OBSERVED", "UNAVAILABLE", "INVALID"]
    usage: TokenUsage | None = None
    structured_output_valid: bool | None = None
    assertion_passed: bool | None = None
    tool_call_correct: bool | None = None
    task_passed: bool | None = None
    rag_metrics: RagComparisonCaseMetrics | None = None

    @model_validator(mode="after")
    def outcome_matches_evidence(self) -> ComparisonSampleResult:
        if (self.outcome_status == "COMPLETED") != (self.failure_category is None):
            raise ValueError("comparison outcome and failure category disagree")
        if self.outcome_status == "COMPLETED" and self.response_sha256 is None:
            raise ValueError("completed call requires a response fingerprint")
        if self.outcome_status != "COMPLETED" and self.response_sha256 is not None:
            raise ValueError("failed call cannot claim a response fingerprint")
        if (self.usage_status == "OBSERVED") != (self.usage is not None):
            raise ValueError("usage status and observed token counts disagree")
        if self.outcome_status != "COMPLETED" and any(
            value is not None
            for value in (
                self.structured_output_valid,
                self.assertion_passed,
                self.tool_call_correct,
                self.task_passed,
            )
        ):
            raise ValueError("failed calls cannot claim output evaluation results")
        return self


class RagComparisonSummary(ComparisonModel):
    evaluator_version: Literal["rag-dataset-v1"] = "rag-dataset-v1"
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str = Field(min_length=1, max_length=128)
    k: int = Field(ge=1, le=100)
    sample_count: int = Field(ge=1, le=MAX_COMPARISON_PROVIDER_CALLS)
    recall_at_k: RagMetricAggregate
    precision_at_k: RagMetricAggregate
    hit_rate_at_k: RagMetricAggregate
    mean_reciprocal_rank: RagMetricAggregate
    ndcg_at_k: RagMetricAggregate
    retrieval_latency_ms: RagMetricAggregate
    citation_validity: RagMetricAggregate


class ComparisonTargetResult(ComparisonModel):
    target: ComparisonTarget
    status: ComparisonStatus
    expected_call_count: int = Field(ge=1, le=MAX_COMPARISON_PROVIDER_CALLS)
    attempted_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    failure_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    samples: tuple[ComparisonSampleResult, ...] = Field(
        max_length=MAX_COMPARISON_PROVIDER_CALLS
    )
    task_pass_rate: ComparisonMeasure
    assertion_pass_rate: ComparisonMeasure
    structured_output_validity: ComparisonMeasure
    tool_call_correctness: ComparisonMeasure
    latency_ms: ComparisonMeasure
    usage: TokenUsageAggregate
    cost: CostEstimate
    rag_metrics: RagComparisonSummary | None = None

    @model_validator(mode="after")
    def counts_match_samples(self) -> ComparisonTargetResult:
        if self.attempted_call_count != len(self.samples):
            raise ValueError("attempt count does not match comparison samples")
        if self.attempted_call_count > self.expected_call_count:
            raise ValueError("attempt count exceeds expected calls")
        has_cancelled_call = any(
            sample.outcome_status == "CANCELLED" for sample in self.samples
        )
        if (self.status == "COMPLETE") != (
            self.attempted_call_count == self.expected_call_count
            and not has_cancelled_call
        ):
            raise ValueError("target completion status does not match attempted calls")
        if self.failure_count != sum(
            sample.outcome_status != "COMPLETED" for sample in self.samples
        ):
            raise ValueError("target failure count does not match sample outcomes")
        sample_keys = [
            (sample.sample_id_sha256, sample.trial_index) for sample in self.samples
        ]
        if len(set(sample_keys)) != len(sample_keys):
            raise ValueError("target comparison sample/trial pairs must be unique")
        if any(
            (sample.rag_metrics is None) != (self.rag_metrics is None)
            for sample in self.samples
        ):
            raise ValueError("per-example and aggregate RAG evidence must align")
        measures = (
            self.task_pass_rate,
            self.assertion_pass_rate,
            self.structured_output_validity,
            self.tool_call_correctness,
            self.latency_ms,
        )
        if any(
            measure.sample_count + measure.unavailable_count != self.expected_call_count
            for measure in measures
        ):
            raise ValueError("metric counts must match expected comparison calls")
        if (
            self.usage.observed_call_count + self.usage.unavailable_call_count
            != self.expected_call_count
        ):
            raise ValueError("usage counts must match expected comparison calls")
        if self.cost.priced_call_count + self.cost.unavailable_call_count != (
            self.expected_call_count
        ):
            raise ValueError("cost counts must match expected comparison calls")
        return self


class ModelComparisonRun(ComparisonModel):
    """Value-free comparison evidence; prompts and model output are never retained."""

    schema_version: Literal[1] = 1
    evaluator_version: Literal["model-comparison-v1"] = "model-comparison-v1"
    comparison_id: str = Field(min_length=36, max_length=36)
    status: ComparisonStatus
    started_at: datetime
    ended_at: datetime
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str | None = Field(default=None, max_length=128)
    rag_k: int = Field(ge=1, le=100)
    dataset_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    config_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    config_summary: ComparisonConfigSummary
    trials: int = Field(ge=1, le=MAX_COMPARISON_TRIALS)
    sample_count: int = Field(ge=1, le=MAX_COMPARISON_DATASET_SAMPLES)
    expected_call_count: int = Field(ge=1, le=MAX_COMPARISON_PROVIDER_CALLS)
    attempted_call_count: int = Field(ge=0, le=MAX_COMPARISON_PROVIDER_CALLS)
    uncertainty_label: Literal["single_observation", "small_sample", "bounded_sample"]
    interpretation_note: str = Field(min_length=1, max_length=256)
    pricing: VersionedPricingTable | None = None
    targets: tuple[ComparisonTargetResult, ...] = Field(
        min_length=1, max_length=MAX_COMPARISON_TARGETS
    )

    @model_validator(mode="after")
    def run_provenance_and_counts_match(self) -> ModelComparisonRun:
        if (
            len(self.comparison_id) != 36
            or any(ord(char) < 32 for char in self.comparison_id)
            or self.started_at.tzinfo is None
            or self.ended_at.tzinfo is None
            or self.ended_at < self.started_at
        ):
            raise ValueError("comparison run identity or timestamps are invalid")
        if self.expected_call_count != sum(
            item.expected_call_count for item in self.targets
        ):
            raise ValueError("run expected-call count does not match its targets")
        if self.attempted_call_count != sum(
            item.attempted_call_count for item in self.targets
        ):
            raise ValueError("run attempt count does not match its targets")
        per_target_expected = self.sample_count * self.trials
        if any(
            target.expected_call_count != per_target_expected for target in self.targets
        ):
            raise ValueError("target expected calls do not match dataset/trial counts")
        if self.expected_call_count != per_target_expected * len(self.targets):
            raise ValueError("run expected calls do not match dataset/trials/targets")
        if self.config_summary.trials != self.trials:
            raise ValueError(
                "run config summary trial count does not match its results"
            )
        target_ids = [
            (item.target.provider_id, item.target.model_id) for item in self.targets
        ]
        if len(set(target_ids)) != len(target_ids):
            raise ValueError("comparison run target identities must be unique")
        has_cancelled_call = any(
            sample.outcome_status == "CANCELLED"
            for target in self.targets
            for sample in target.samples
        )
        if (self.status == "COMPLETE") != (
            self.attempted_call_count == self.expected_call_count
            and not has_cancelled_call
        ):
            raise ValueError("run status does not match attempted calls")
        return self


class ComparisonCancelledError(asyncio.CancelledError):
    """Cancellation signal carrying completed and in-flight comparison evidence."""

    def __init__(self, partial_result: ModelComparisonRun) -> None:
        self.partial_result = partial_result
        super().__init__(
            "Model comparison was cancelled; partial evidence is attached."
        )


async def compare_models(
    *,
    dataset: ModelComparisonDataset,
    targets: Sequence[ComparisonTarget],
    providers: ModelProviderRegistry,
    config: ComparisonConfig | None = None,
    pricing: VersionedPricingTable | None = None,
) -> ModelComparisonRun:
    """Run the same bounded cases across explicitly registered targets.

    Provider errors are recorded as sanitized outcomes and do not stop other trials.
    Cancellation propagates as ``ComparisonCancelledError`` with partial evidence.
    """
    if not isinstance(dataset, ModelComparisonDataset):
        raise ValueError("dataset must be a ModelComparisonDataset")
    if not isinstance(providers, ModelProviderRegistry):
        raise ValueError("providers must be an explicit ModelProviderRegistry")
    active_config = config or ComparisonConfig()
    if not isinstance(active_config, ComparisonConfig):
        raise ValueError("config must be a ComparisonConfig")
    if (
        not isinstance(targets, (tuple, list))
        or not 1 <= len(targets) <= MAX_COMPARISON_TARGETS
    ):
        raise ValueError("comparison requires 1 to 8 explicit provider/model targets")
    if any(not isinstance(target, ComparisonTarget) for target in targets):
        raise ValueError("comparison targets must use ComparisonTarget values")
    target_keys = [(target.provider_id, target.model_id) for target in targets]
    if len(set(target_keys)) != len(target_keys):
        raise ValueError("provider/model comparison targets must be unique")
    if pricing is not None and not isinstance(pricing, VersionedPricingTable):
        raise ValueError("pricing must be a VersionedPricingTable")
    expected_calls = len(dataset.samples) * active_config.trials * len(targets)
    if expected_calls > MAX_COMPARISON_PROVIDER_CALLS:
        raise ValueError("comparison exceeds the 1000 provider call limit")

    resolved: list[tuple[ComparisonTarget, ModelProvider]] = []
    for target in targets:
        try:
            provider = providers.get(target.provider_id)
        except ProviderConfigurationError:
            raise ValueError("selected model provider is not registered") from None
        resolved.append((target, provider))

    # Validate each target-specific request before the first provider call. A
    # longer model ID or later seed can push a valid dataset over the request cap.
    for target in targets:
        for sample in dataset.samples:
            seed = 2**31 - 1 if target.supports_seed else None
            try:
                _make_request(sample, target.model_id, active_config, seed)
            except ValueError:
                raise ValueError(
                    "comparison request exceeds the configured provider bounds"
                ) from None

    started_at = datetime.now(UTC)
    dataset_digest = _sha256(
        dataset.model_dump(mode="json"), max_bytes=MAX_COMPARISON_DATASET_BYTES
    )
    config_digest = _configuration_digest(active_config, targets, pricing)
    prepared_expectations = {
        sample.sample_id: (
            None
            if sample.expected_output is None
            else canonicalize_json_value(sample.expected_output),
            None
            if sample.expected_tool_calls is None
            else canonicalize_json_value(
                [
                    {"name": call.name, "arguments": call.arguments}
                    for call in sample.expected_tool_calls
                ]
            ),
        )
        for sample in dataset.samples
    }
    rows: list[list[ComparisonSampleResult]] = [[] for _ in targets]
    rag_rows: list[list[RagDatasetSample]] = [[] for _ in targets]
    has_rag = dataset.corpus_version is not None and any(
        sample.rag is not None for sample in dataset.samples
    )
    for trial_index in range(1, active_config.trials + 1):
        for sample in dataset.samples:
            for target_index, (target, provider) in enumerate(resolved):
                seed = (
                    _trial_seed(active_config.base_seed, sample.sample_id, trial_index)
                    if target.supports_seed
                    else None
                )
                request = _make_request(sample, target.model_id, active_config, seed)
                started = time.perf_counter()
                try:
                    response = await asyncio.wait_for(
                        provider.generate(request),
                        timeout=active_config.request_timeout_seconds,
                    )
                except asyncio.CancelledError:
                    row = _failed_sample(
                        sample,
                        trial_index,
                        seed,
                        status="CANCELLED",
                        category="cancelled",
                        latency_ms=_elapsed_ms(started),
                    )
                    if has_rag:
                        rag_sample = _rag_sample(sample, trial_index, None)
                        rag_rows[target_index].append(rag_sample)
                        row = _attach_rag_metrics(
                            row,
                            _single_rag_metrics(dataset, sample, trial_index, None),
                        )
                    rows[target_index].append(row)
                    partial = _build_run(
                        status="PARTIAL",
                        started_at=started_at,
                        dataset=dataset,
                        dataset_sha256=dataset_digest,
                        config_sha256=config_digest,
                        config=active_config,
                        target_rows=rows,
                        rag_rows=rag_rows,
                        targets=targets,
                        pricing=pricing,
                        expected_call_count=expected_calls,
                    )
                    raise ComparisonCancelledError(partial) from None
                except TimeoutError:
                    row = _failed_sample(
                        sample,
                        trial_index,
                        seed,
                        status="PROVIDER_ERROR",
                        category="timeout",
                        latency_ms=_elapsed_ms(started),
                    )
                except Exception as error:
                    row = _failed_sample(
                        sample,
                        trial_index,
                        seed,
                        status="PROVIDER_ERROR",
                        category=_failure_category(error),
                        latency_ms=_elapsed_ms(started),
                    )
                else:
                    if not isinstance(response, ModelResponse):
                        row = _failed_sample(
                            sample,
                            trial_index,
                            seed,
                            status="PROVIDER_ERROR",
                            category="malformed_response",
                            latency_ms=_elapsed_ms(started),
                        )
                    else:
                        expected_output_json, expected_tool_calls_json = (
                            prepared_expectations[sample.sample_id]
                        )
                        row, parsed = _completed_sample(
                            sample,
                            trial_index,
                            seed,
                            response,
                            expected_output_json=expected_output_json,
                            expected_tool_calls_json=expected_tool_calls_json,
                            latency_ms=_elapsed_ms(started),
                        )
                        if has_rag:
                            answer_result: AnswerEvaluationResult | None = None
                            if (
                                parsed is not None
                                and sample.rag is not None
                                and sample.rag.answer_spec is not None
                            ):
                                answer_result = evaluate_answer(
                                    parsed,
                                    sample.rag.documents,
                                    sample.rag.answer_spec,
                                )
                            rag_rows[target_index].append(
                                _rag_sample(sample, trial_index, answer_result)
                            )
                            row = _attach_rag_metrics(
                                row,
                                _single_rag_metrics(
                                    dataset, sample, trial_index, answer_result
                                ),
                            )
                if has_rag and row.outcome_status != "COMPLETED":
                    rag_rows[target_index].append(
                        _rag_sample(sample, trial_index, None)
                    )
                    row = _attach_rag_metrics(
                        row, _single_rag_metrics(dataset, sample, trial_index, None)
                    )
                rows[target_index].append(row)

    return _build_run(
        status="COMPLETE",
        started_at=started_at,
        dataset=dataset,
        dataset_sha256=dataset_digest,
        config_sha256=config_digest,
        config=active_config,
        target_rows=rows,
        rag_rows=rag_rows,
        targets=targets,
        pricing=pricing,
        expected_call_count=expected_calls,
    )


def _make_request(
    sample: ComparisonSample,
    model_id: str,
    config: ComparisonConfig,
    seed: int | None,
) -> ModelRequest:
    parameters = config.generation_parameters.model_copy(update={"seed": seed})
    return ModelRequest(
        model=model_id,
        messages=sample.messages,
        tools=sample.tools,
        parameters=parameters,
    )


def _trial_seed(base_seed: int, sample_id: str, trial_index: int) -> int:
    payload = canonicalize_json_value(
        {
            "algorithm": "agentrix-model-comparison-seed-v1",
            "base_seed": base_seed,
            "sample_id": sample_id,
            "trial_index": trial_index,
        }
    ).encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:4], "big") & 0x7FFFFFFF


def _completed_sample(
    sample: ComparisonSample,
    trial_index: int,
    seed: int | None,
    response: ModelResponse,
    *,
    expected_output_json: str | None,
    expected_tool_calls_json: str | None,
    latency_ms: float,
) -> tuple[ComparisonSampleResult, JsonObject | None]:
    parsed = (
        _parse_json(response.content)
        if (
            sample.expect_json
            or sample.expected_output is not None
            or (sample.rag is not None and sample.rag.answer_spec is not None)
        )
        else None
    )
    structured_valid = (
        parsed is not None
        if sample.expect_json or sample.expected_output is not None
        else None
    )
    assertion_passed: bool | None = None
    if sample.expected_output is not None:
        assertion_passed = (
            parsed is not None
            and canonicalize_json_value(parsed) == expected_output_json
        )
    tool_call_correct: bool | None = None
    if sample.expected_tool_calls is not None:
        observed = [
            {"name": call.name, "arguments": call.arguments}
            for call in response.tool_calls
        ]
        tool_call_correct = expected_tool_calls_json == canonicalize_json_value(
            observed
        )
    defined_checks = tuple(
        item for item in (assertion_passed, tool_call_correct) if item is not None
    )
    task_passed = all(defined_checks) if defined_checks else None
    usage, usage_status = _observed_usage(response.usage)
    output_fingerprint = _sha256(
        {
            "content": response.content,
            "tool_calls": [
                {"name": call.name, "arguments": call.arguments}
                for call in response.tool_calls
            ],
        },
        max_bytes=MAX_COMPARISON_RESULT_BYTES,
    )
    return (
        ComparisonSampleResult(
            sample_id_sha256=_sample_hash(sample.sample_id),
            trial_index=trial_index,
            seed=seed,
            outcome_status="COMPLETED",
            response_sha256=output_fingerprint,
            provider_model_id=response.provider_model_id,
            latency_ms=latency_ms,
            usage_status=usage_status,
            usage=usage,
            structured_output_valid=structured_valid,
            assertion_passed=assertion_passed,
            tool_call_correct=tool_call_correct,
            task_passed=task_passed,
        ),
        parsed,
    )


def _failed_sample(
    sample: ComparisonSample,
    trial_index: int,
    seed: int | None,
    *,
    status: Literal["PROVIDER_ERROR", "CANCELLED"],
    category: ComparisonFailureCategory,
    latency_ms: float,
) -> ComparisonSampleResult:
    return ComparisonSampleResult(
        sample_id_sha256=_sample_hash(sample.sample_id),
        trial_index=trial_index,
        seed=seed,
        outcome_status=status,
        failure_category=category,
        latency_ms=latency_ms,
        usage_status="UNAVAILABLE",
    )


def _failure_category(error: Exception) -> ComparisonFailureCategory:
    if isinstance(error, ProviderTimeoutError):
        return "provider_timeout"
    if isinstance(error, ProviderRateLimitError):
        return "provider_rate_limit"
    if isinstance(error, ProviderConnectionError):
        return "provider_connection"
    if isinstance(error, ProviderModelNotFoundError):
        return "provider_model_not_found"
    if isinstance(error, ProviderConfigurationError):
        return "provider_configuration"
    if isinstance(error, MalformedModelResponseError):
        return "malformed_model_response"
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(error, (ModelProviderError, ManagedCallError)):
        return "provider_error"
    return "provider_error"


def _parse_json(content: str) -> JsonObject | None:
    try:
        if len(content.encode("utf-8")) > MAX_COMPARISON_RESPONSE_BYTES:
            return None
        value = json.loads(
            content,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(value, dict):
            return None
        return to_json_object(value)
    except (TypeError, ValueError, RecursionError, UnicodeError):
        return None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"non-finite JSON number {value} is not permitted")


def _observed_usage(
    usage: TokenUsage | None,
) -> tuple[TokenUsage | None, Literal["OBSERVED", "UNAVAILABLE", "INVALID"]]:
    if usage is None:
        return None, "UNAVAILABLE"
    values = (usage.input_tokens, usage.output_tokens, usage.total_tokens)
    if any(value > MAX_COMPARISON_TOKEN_COUNT for value in values):
        return None, "INVALID"
    return usage, "OBSERVED"


def _rag_sample(
    sample: ComparisonSample,
    trial_index: int,
    answer_result: AnswerEvaluationResult | None,
) -> RagDatasetSample:
    rag = sample.rag
    return RagDatasetSample(
        query_id=f"{_sample_hash(sample.sample_id)}-t{trial_index}",
        ranked_document_ids=() if rag is None else rag.ranked_document_ids,
        relevance={} if rag is None else rag.relevance,
        retrieval_latency_ms=None if rag is None else rag.retrieval_latency_ms,
        answer_result=answer_result,
    )


def _single_rag_metrics(
    dataset: ModelComparisonDataset,
    sample: ComparisonSample,
    trial_index: int,
    answer_result: AnswerEvaluationResult | None,
) -> RagComparisonCaseMetrics:
    if dataset.corpus_version is None:
        raise ValueError("RAG metrics require a corpus version")
    report = evaluate_rag_dataset(
        dataset_id=dataset.dataset_id,
        dataset_version=dataset.dataset_version,
        corpus_version=dataset.corpus_version,
        k=dataset.rag_k,
        samples=(_rag_sample(sample, trial_index, answer_result),),
    )
    example = report.examples[0]
    retrieval = example.retrieval
    return RagComparisonCaseMetrics(
        evaluator_version=report.evaluator_version,
        k=retrieval.k,
        retrieval_status=retrieval.status,
        recall_at_k=retrieval.recall_at_k,
        precision_at_k=retrieval.precision_at_k,
        hit_rate_at_k=retrieval.hit_rate_at_k,
        mean_reciprocal_rank=retrieval.mean_reciprocal_rank,
        ndcg_at_k=retrieval.ndcg_at_k,
        retrieval_latency_ms=example.retrieval_latency_ms,
        answer_passed=example.answer_passed,
        citation_valid=example.citation_valid,
    )


def _attach_rag_metrics(
    row: ComparisonSampleResult, metrics: RagComparisonCaseMetrics
) -> ComparisonSampleResult:
    return ComparisonSampleResult.model_validate(
        {**row.model_dump(), "rag_metrics": metrics.model_dump()}, strict=True
    )


def _build_run(
    *,
    status: ComparisonStatus,
    started_at: datetime,
    dataset: ModelComparisonDataset,
    dataset_sha256: str,
    config_sha256: str,
    config: ComparisonConfig,
    target_rows: list[list[ComparisonSampleResult]],
    rag_rows: list[list[RagDatasetSample]],
    targets: Sequence[ComparisonTarget],
    pricing: VersionedPricingTable | None,
    expected_call_count: int,
) -> ModelComparisonRun:
    per_target_expected = len(dataset.samples) * config.trials
    target_results: list[ComparisonTargetResult] = []
    for index, target in enumerate(targets):
        rows = target_rows[index]
        latency_values = [row.latency_ms for row in rows if row.latency_ms is not None]
        task_values = [row.task_passed for row in rows]
        assertion_values = [row.assertion_passed for row in rows]
        structured_values = [row.structured_output_valid for row in rows]
        tool_values = [row.tool_call_correct for row in rows]
        usage_rows = [row.usage for row in rows if row.usage is not None]
        usage_count = len(usage_rows)
        usage_unavailable = per_target_expected - usage_count
        if usage_count == 0:
            usage_aggregate = TokenUsageAggregate(
                status="UNAVAILABLE",
                observed_call_count=0,
                unavailable_call_count=per_target_expected,
            )
        else:
            usage_aggregate = TokenUsageAggregate(
                status=("AVAILABLE" if usage_unavailable == 0 else "PARTIAL"),
                observed_call_count=usage_count,
                unavailable_call_count=usage_unavailable,
                input_tokens=sum(item.input_tokens for item in usage_rows),
                output_tokens=sum(item.output_tokens for item in usage_rows),
                total_tokens=sum(item.total_tokens for item in usage_rows),
            )
        cost = _cost_estimate(
            target,
            rows,
            expected_call_count=per_target_expected,
            pricing=pricing,
        )
        rag_summary = None
        if dataset.corpus_version is not None and rag_rows[index]:
            report = evaluate_rag_dataset(
                dataset_id=dataset.dataset_id,
                dataset_version=dataset.dataset_version,
                corpus_version=dataset.corpus_version,
                k=dataset.rag_k,
                samples=tuple(rag_rows[index]),
            )
            rag_summary = RagComparisonSummary(
                dataset_id=report.dataset_id,
                dataset_version=report.dataset_version,
                corpus_version=report.corpus_version,
                k=report.k,
                sample_count=report.sample_count,
                recall_at_k=report.recall_at_k,
                precision_at_k=report.precision_at_k,
                hit_rate_at_k=report.hit_rate_at_k,
                mean_reciprocal_rank=report.mean_reciprocal_rank,
                ndcg_at_k=report.ndcg_at_k,
                retrieval_latency_ms=report.retrieval_latency_ms,
                citation_validity=report.citation_validity,
            )
        target_results.append(
            ComparisonTargetResult(
                target=target,
                status=(
                    "COMPLETE"
                    if len(rows) == per_target_expected
                    and not any(row.outcome_status == "CANCELLED" for row in rows)
                    else "PARTIAL"
                ),
                expected_call_count=per_target_expected,
                attempted_call_count=len(rows),
                failure_count=sum(row.outcome_status != "COMPLETED" for row in rows),
                samples=tuple(rows),
                task_pass_rate=_measure(
                    task_values, expected=per_target_expected, kind="rate"
                ),
                assertion_pass_rate=_measure(
                    assertion_values, expected=per_target_expected, kind="rate"
                ),
                structured_output_validity=_measure(
                    structured_values, expected=per_target_expected, kind="rate"
                ),
                tool_call_correctness=_measure(
                    tool_values, expected=per_target_expected, kind="rate"
                ),
                latency_ms=_measure(
                    latency_values, expected=per_target_expected, kind="latency_ms"
                ),
                usage=usage_aggregate,
                cost=cost,
                rag_metrics=rag_summary,
            )
        )
    ended_at = datetime.now(UTC)
    observation_count = len(dataset.samples) * config.trials
    uncertainty_label: Literal[
        "single_observation", "small_sample", "bounded_sample"
    ] = (
        "single_observation"
        if observation_count == 1
        else "small_sample"
        if observation_count < 30
        else "bounded_sample"
    )
    return ModelComparisonRun(
        comparison_id=str(uuid4()),
        status=status,
        started_at=started_at,
        ended_at=ended_at,
        dataset_id=dataset.dataset_id,
        dataset_version=dataset.dataset_version,
        corpus_version=dataset.corpus_version,
        rag_k=dataset.rag_k,
        dataset_sha256=dataset_sha256,
        config_sha256=config_sha256,
        config_summary=_config_summary(config),
        trials=config.trials,
        sample_count=len(dataset.samples),
        expected_call_count=expected_call_count,
        attempted_call_count=sum(len(rows) for rows in target_rows),
        uncertainty_label=uncertainty_label,
        interpretation_note=(
            "This bounded sample is descriptive and does not establish "
            "model superiority."
        ),
        pricing=pricing,
        targets=tuple(target_results),
    )


def _measure(
    values: Sequence[float | bool | None], *, expected: int, kind: AggregateKind
) -> ComparisonMeasure:
    numeric = sorted(float(value) for value in values if value is not None)
    if not numeric:
        return ComparisonMeasure(
            status="UNAVAILABLE",
            kind=kind,
            sample_count=0,
            unavailable_count=expected,
        )
    return ComparisonMeasure(
        status="AVAILABLE",
        kind=kind,
        sample_count=len(numeric),
        unavailable_count=expected - len(numeric),
        mean=sum(numeric) / len(numeric),
        p50=_quantile(numeric, 0.5),
        p95=_quantile(numeric, 0.95),
        p99=_quantile(numeric, 0.99),
    )


def _quantile(values: Sequence[float], probability: float) -> float:
    position = (len(values) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    fraction = position - lower
    return values[lower] * (1 - fraction) + values[upper] * fraction


def _cost_estimate(
    target: ComparisonTarget,
    rows: Sequence[ComparisonSampleResult],
    *,
    expected_call_count: int,
    pricing: VersionedPricingTable | None,
) -> CostEstimate:
    if pricing is None:
        return CostEstimate(
            status="UNAVAILABLE",
            priced_call_count=0,
            unavailable_call_count=expected_call_count,
        )
    entry = next(
        (
            item
            for item in pricing.entries
            if item.provider_id == target.provider_id
            and item.model_id == target.model_id
        ),
        None,
    )
    if entry is None:
        return CostEstimate(
            status="UNAVAILABLE",
            pricing_source_id=pricing.source_id,
            pricing_version=pricing.version,
            priced_call_count=0,
            unavailable_call_count=expected_call_count,
        )
    costs: list[float] = []
    for row in rows:
        if row.usage is None or (
            row.usage.input_tokens + row.usage.output_tokens != row.usage.total_tokens
        ):
            continue
        estimated = (
            row.usage.input_tokens * entry.input_usd_per_million_tokens
            + row.usage.output_tokens * entry.output_usd_per_million_tokens
        ) / 1_000_000
        if math.isfinite(estimated):
            costs.append(estimated)
    if not costs:
        return CostEstimate(
            status="UNAVAILABLE",
            pricing_source_id=pricing.source_id,
            pricing_version=pricing.version,
            priced_call_count=0,
            unavailable_call_count=expected_call_count,
        )
    unavailable = expected_call_count - len(costs)
    return CostEstimate(
        status="AVAILABLE" if unavailable == 0 else "PARTIAL",
        pricing_source_id=pricing.source_id,
        pricing_version=pricing.version,
        priced_call_count=len(costs),
        unavailable_call_count=unavailable,
        known_estimated_total_usd=sum(costs),
    )


def _configuration_digest(
    config: ComparisonConfig,
    targets: Sequence[ComparisonTarget],
    pricing: VersionedPricingTable | None,
) -> str:
    return _sha256(
        {
            "config_summary": _config_summary(config).model_dump(mode="json"),
            "targets": [target.model_dump(mode="json") for target in targets],
            "pricing": None if pricing is None else pricing.model_dump(mode="json"),
        },
        max_bytes=MAX_COMPARISON_DATASET_BYTES,
    )


def _config_summary(config: ComparisonConfig) -> ComparisonConfigSummary:
    parameters = config.generation_parameters
    if parameters.max_tokens is None:
        raise ValueError("comparison config requires an explicit max_tokens limit")
    return ComparisonConfigSummary(
        trials=config.trials,
        base_seed=config.base_seed,
        request_timeout_seconds=config.request_timeout_seconds,
        temperature=parameters.temperature,
        top_p=parameters.top_p,
        max_tokens=parameters.max_tokens,
        stop_sequences_configured=bool(parameters.stop),
    )


def _sha256(value: object, *, max_bytes: int) -> str:
    canonical = canonicalize_json_value(value, max_bytes=max_bytes).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _sample_hash(sample_id: str) -> str:
    return "sha256:" + hashlib.sha256(sample_id.encode("utf-8")).hexdigest()


def _elapsed_ms(started: float) -> float:
    return max(0.0, (time.perf_counter() - started) * 1000)
