from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from agentrix.evaluation.comparison import (
    ComparisonCancelledError,
    ComparisonConfig,
    ComparisonTarget,
    PricingEntry,
    VersionedPricingTable,
    _trial_seed,
    compare_models,
)
from agentrix.evaluation.comparison_artifacts import (
    ComparisonArtifactReadError,
    read_model_comparison_artifact,
    write_model_comparison_artifact,
)
from agentrix.evaluation.datasets import (
    ComparisonRagEvidence,
    ComparisonSample,
    ExpectedToolCall,
    ModelComparisonDataset,
)
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ModelToolDefinition,
    RetrievalDocument,
    TokenUsage,
)
from agentrix.managed.providers import DeterministicFakeProvider, ModelProviderRegistry
from agentrix.rag.evaluation import AnswerEvaluationSpec


def _run_immediate[Result](coroutine: Coroutine[Any, Any, Result]) -> Result:
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    coroutine.close()
    raise AssertionError("offline comparison unexpectedly suspended")


@pytest.fixture(autouse=True)
def immediate_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    async def immediate(awaitable, timeout):
        del timeout
        return await awaitable

    monkeypatch.setattr(asyncio, "wait_for", immediate)


def _dataset(
    *,
    count: int = 1,
    secret_prompt: str = "What is the result?",
    with_rag: bool = True,
) -> ModelComparisonDataset:
    rag = (
        ComparisonRagEvidence(
            ranked_document_ids=("policy-a",),
            relevance={"policy-a": 1},
            documents=(
                RetrievalDocument(
                    document_id="policy-a", content="The answer is okay."
                ),
            ),
            answer_spec=AnswerEvaluationSpec(
                required_fields=("answer", "citations"), required_citations=True
            ),
            retrieval_latency_ms=7.5,
        )
        if with_rag
        else None
    )
    return ModelComparisonDataset(
        dataset_id="acceptance-fixture",
        dataset_version="2026-10-27",
        corpus_version="policy-v1" if with_rag else None,
        rag_k=3,
        samples=tuple(
            ComparisonSample(
                sample_id=f"query-{index}",
                messages=(ModelMessage(role="user", content=secret_prompt),),
                expect_json=True,
                expected_output={"answer": "okay", "citations": ["policy-a"]},
                expected_tool_calls=(),
                rag=rag,
            )
            for index in range(count)
        ),
    )


def _registry(*, alpha: object | None = None, beta: object | None = None):
    registry = ModelProviderRegistry()
    if alpha is not None:
        registry.register("alpha", alpha)
    if beta is not None:
        registry.register("beta", beta)
    return registry


def _response(answer: str = "okay", *, usage: bool = True) -> ModelResponse:
    return ModelResponse(
        content='{"answer":"' + answer + '","citations":["policy-a"]}',
        usage=(
            TokenUsage(input_tokens=2, output_tokens=3, total_tokens=5)
            if usage
            else None
        ),
        provider_model_id="observed-model-alias",
    )


def test_comparison_runs_same_cases_repeatedly_and_aggregates_observed_evidence() -> (
    None
):
    alpha = DeterministicFakeProvider({"alpha-v1": _response()})
    beta = DeterministicFakeProvider({"beta-v2": _response()})
    providers = _registry(alpha=alpha, beta=beta)
    pricing = VersionedPricingTable(
        source_id="fixture-prices",
        version="2026-10",
        entries=(
            PricingEntry(
                provider_id="alpha",
                model_id="alpha-v1",
                input_usd_per_million_tokens=1.0,
                output_usd_per_million_tokens=2.0,
            ),
            PricingEntry(
                provider_id="beta",
                model_id="beta-v2",
                input_usd_per_million_tokens=3.0,
                output_usd_per_million_tokens=4.0,
            ),
        ),
    )

    result = _run_immediate(
        compare_models(
            dataset=_dataset(count=2),
            targets=(
                ComparisonTarget(
                    provider_id="alpha", model_id="alpha-v1", supports_seed=True
                ),
                ComparisonTarget(
                    provider_id="beta", model_id="beta-v2", supports_seed=True
                ),
            ),
            providers=providers,
            config=ComparisonConfig(
                trials=2,
                base_seed=41,
                request_timeout_seconds=3.0,
                generation_parameters=GenerationParameters(
                    temperature=0.0, max_tokens=64
                ),
            ),
            pricing=pricing,
        )
    )

    assert result.status == "COMPLETE"
    assert result.evaluator_version == "model-comparison-v1"
    assert result.rag_k == 3
    assert result.expected_call_count == 8
    assert len(result.targets) == 2
    for target in result.targets:
        assert target.expected_call_count == 4
        assert target.attempted_call_count == 4
        assert target.task_pass_rate.mean == 1.0
        assert target.structured_output_validity.mean == 1.0
        assert target.tool_call_correctness.mean == 1.0
        assert target.rag_metrics is not None
        assert target.rag_metrics.k == 3
        assert target.rag_metrics.evaluator_version == "rag-dataset-v1"
        assert target.rag_metrics.citation_validity.mean == 1.0
        assert target.samples[0].rag_metrics is not None
        assert target.samples[0].rag_metrics.k == 3
        assert target.samples[0].rag_metrics.retrieval_status == "AVAILABLE"
        assert target.samples[0].rag_metrics.citation_valid is True
        assert target.usage.total_tokens == 20
        assert target.cost.status == "AVAILABLE"
        assert target.cost.known_estimated_total_usd == pytest.approx(
            0.000032 if target.target.provider_id == "alpha" else 0.000072
        )
        assert len({sample.seed for sample in target.samples}) == 4
    alpha_seeds = [sample.seed for sample in result.targets[0].samples]
    beta_seeds = [sample.seed for sample in result.targets[1].samples]
    assert alpha_seeds == beta_seeds
    assert result.uncertainty_label == "small_sample"


def test_dataset_and_target_validation_reject_duplicates_and_unbounded_call_count() -> (
    None
):
    sample = _dataset(count=1).samples[0]
    with pytest.raises(ValueError, match="unique"):
        ModelComparisonDataset(
            dataset_id="bad",
            dataset_version="v1",
            corpus_version="policy-v1",
            samples=(sample, sample),
        )

    provider = DeterministicFakeProvider(
        {f"alpha-v{index}": _response() for index in range(8)}
    )
    with pytest.raises(ValueError, match="provider call limit"):
        _run_immediate(
            compare_models(
                dataset=_dataset(count=50),
                targets=tuple(
                    ComparisonTarget(provider_id="alpha", model_id=f"alpha-v{index}")
                    for index in range(8)
                ),
                providers=_registry(alpha=provider),
                config=ComparisonConfig(trials=10),
            )
        )


def test_target_specific_request_bounds_fail_before_any_provider_call() -> None:
    class CountingProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, request, /) -> ModelResponse:
            self.calls += 1
            return _response()

    provider = CountingProvider()
    dataset = ModelComparisonDataset(
        dataset_id="large-valid-dataset",
        dataset_version="v1",
        samples=(
            ComparisonSample(
                sample_id="near-limit",
                messages=(ModelMessage(role="user", content="x" * 261_900),),
            ),
        ),
    )
    target = ComparisonTarget(provider_id="alpha", model_id="m" * 256)

    with pytest.raises(ValueError, match="provider bounds"):
        _run_immediate(
            compare_models(
                dataset=dataset,
                targets=(target,),
                providers=_registry(alpha=provider),
            )
        )
    assert provider.calls == 0


def test_seed_upper_bound_fails_before_any_provider_call() -> None:
    class CountingProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, request, /) -> ModelResponse:
            self.calls += 1
            return _response()

    provider = CountingProvider()
    sample_id = "near-limit"
    first_seed = _trial_seed(1, sample_id, 1)
    second_seed = _trial_seed(1, sample_id, 2)
    assert len(str(first_seed)) < len(str(second_seed))
    messages = (ModelMessage(role="user", content="x" * 261_698),)
    ModelRequest(
        model="m" * 256,
        messages=messages,
        parameters=GenerationParameters(max_tokens=256, seed=first_seed),
    )
    with pytest.raises(ValueError):
        ModelRequest(
            model="m" * 256,
            messages=messages,
            parameters=GenerationParameters(max_tokens=256, seed=second_seed),
        )
    dataset = ModelComparisonDataset(
        dataset_id="seed-limit-dataset",
        dataset_version="v1",
        samples=(ComparisonSample(sample_id=sample_id, messages=messages),),
    )

    with pytest.raises(ValueError, match="provider bounds"):
        _run_immediate(
            compare_models(
                dataset=dataset,
                targets=(
                    ComparisonTarget(
                        provider_id="alpha", model_id="m" * 256, supports_seed=True
                    ),
                ),
                providers=_registry(alpha=provider),
                config=ComparisonConfig(
                    trials=2,
                    base_seed=1,
                    generation_parameters=GenerationParameters(max_tokens=256),
                ),
            )
        )
    assert provider.calls == 0


def test_provider_failure_is_sanitized_and_other_targets_continue() -> None:
    class SecretProvider:
        async def generate(self, request, /) -> ModelResponse:
            del request
            raise RuntimeError("provider leaked api-key-secret-value")

    result = _run_immediate(
        compare_models(
            dataset=_dataset(with_rag=False),
            targets=(
                ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),
                ComparisonTarget(provider_id="beta", model_id="beta-v1"),
            ),
            providers=_registry(
                alpha=SecretProvider(),
                beta=DeterministicFakeProvider({"beta-v1": _response()}),
            ),
            config=ComparisonConfig(trials=1),
        )
    )

    assert result.status == "COMPLETE"
    failed, succeeded = result.targets
    assert failed.samples[0].outcome_status == "PROVIDER_ERROR"
    assert failed.samples[0].failure_category == "provider_error"
    assert failed.task_pass_rate.status == "UNAVAILABLE"
    assert succeeded.task_pass_rate.mean == 1.0
    assert "api-key-secret-value" not in result.model_dump_json()


def test_cancellation_raises_with_bounded_partial_evidence() -> None:
    class CancelSecondProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, request, /) -> ModelResponse:
            del request
            self.calls += 1
            if self.calls == 2:
                raise asyncio.CancelledError
            return _response()

    with pytest.raises(ComparisonCancelledError) as raised:
        _run_immediate(
            compare_models(
                dataset=_dataset(count=2, with_rag=False),
                targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
                providers=_registry(alpha=CancelSecondProvider()),
                config=ComparisonConfig(trials=1),
            )
        )

    partial = raised.value.partial_result
    assert partial.status == "PARTIAL"
    assert partial.targets[0].attempted_call_count == 2
    assert partial.targets[0].samples[0].outcome_status == "COMPLETED"
    assert partial.targets[0].samples[1].outcome_status == "CANCELLED"
    assert partial.targets[0].samples[1].failure_category == "cancelled"


def test_cancelled_provider_does_not_claim_task_success() -> None:
    class StopProvider:
        async def generate(self, request, /) -> ModelResponse:
            del request
            raise asyncio.CancelledError

    with pytest.raises(ComparisonCancelledError) as raised:
        _run_immediate(
            compare_models(
                dataset=_dataset(with_rag=False),
                targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
                providers=_registry(alpha=StopProvider()),
                config=ComparisonConfig(trials=1),
            )
        )

    row = raised.value.partial_result.targets[0].samples[0]
    assert row.task_passed is None
    assert row.structured_output_valid is None


def test_absent_pricing_or_usage_keeps_cost_unavailable() -> None:
    result = _run_immediate(
        compare_models(
            dataset=_dataset(with_rag=False),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(
                alpha=DeterministicFakeProvider({"alpha-v1": _response(usage=False)})
            ),
            config=ComparisonConfig(trials=1),
        )
    )

    assert result.targets[0].usage.total_tokens is None
    assert result.targets[0].cost.status == "UNAVAILABLE"
    assert result.targets[0].cost.known_estimated_total_usd is None


def test_repeat_runs_with_same_fixture_have_same_seed_and_evidence_hashes() -> None:
    def run_once():
        return _run_immediate(
            compare_models(
                dataset=_dataset(with_rag=False),
                targets=(
                    ComparisonTarget(
                        provider_id="alpha", model_id="alpha-v1", supports_seed=True
                    ),
                ),
                providers=_registry(
                    alpha=DeterministicFakeProvider({"alpha-v1": _response()})
                ),
                config=ComparisonConfig(trials=3, base_seed=9001),
            )
        )

    first = run_once().targets[0].samples
    second = run_once().targets[0].samples
    assert [(item.seed, item.response_sha256) for item in first] == [
        (item.seed, item.response_sha256) for item in second
    ]


def test_comparison_artifact_is_bounded_redacted_and_tamper_checked(
    tmp_path: Path,
) -> None:
    result = _run_immediate(
        compare_models(
            dataset=_dataset(secret_prompt="sk-secret-looking-prompt", with_rag=False),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(
                alpha=DeterministicFakeProvider(
                    {"alpha-v1": ModelResponse(content="sk-secret-looking-response")}
                )
            ),
            config=ComparisonConfig(
                trials=1,
                generation_parameters=GenerationParameters(
                    max_tokens=256, stop=("sk-secret-looking-stop",)
                ),
            ),
        )
    )

    path = write_model_comparison_artifact(result, tmp_path)
    payload = path.read_text(encoding="utf-8")
    assert "sk-secret-looking-prompt" not in payload
    assert "sk-secret-looking-response" not in payload
    assert "sk-secret-looking-stop" not in payload
    assert result.config_summary.stop_sequences_configured is True
    another_stop_result = _run_immediate(
        compare_models(
            dataset=_dataset(secret_prompt="sk-secret-looking-prompt", with_rag=False),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(
                alpha=DeterministicFakeProvider(
                    {"alpha-v1": ModelResponse(content="sk-secret-looking-response")}
                )
            ),
            config=ComparisonConfig(
                trials=1,
                generation_parameters=GenerationParameters(
                    max_tokens=256, stop=("a-different-sensitive-stop",)
                ),
            ),
        )
    )
    assert another_stop_result.config_sha256 == result.config_sha256
    loaded = read_model_comparison_artifact(path)
    assert loaded.comparison_sha256

    changed = payload.replace('"task_passed":false', '"task_passed":true', 1)
    assert changed != payload
    path.write_text(changed, encoding="utf-8")
    with pytest.raises(ComparisonArtifactReadError, match="integrity"):
        read_model_comparison_artifact(path)


def test_pricing_table_rejects_duplicate_keys_and_invalid_versions() -> None:
    entry = PricingEntry(
        provider_id="alpha",
        model_id="alpha-v1",
        input_usd_per_million_tokens=1.0,
        output_usd_per_million_tokens=1.0,
    )
    with pytest.raises(ValueError, match="unique"):
        VersionedPricingTable(source_id="prices", version="v1", entries=(entry, entry))
    with pytest.raises(ValueError):
        VersionedPricingTable(source_id="prices", version="", entries=(entry,))


def test_tool_call_expectations_compare_names_and_arguments() -> None:
    sample = ComparisonSample(
        sample_id="create-ticket",
        messages=(ModelMessage(role="user", content="Open a ticket."),),
        tools=(
            ModelToolDefinition(
                name="create_ticket",
                description="Create a support ticket.",
                parameters={
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                },
            ),
        ),
        expected_tool_calls=(
            ExpectedToolCall(name="create_ticket", arguments={"title": "Delivery"}),
        ),
    )
    provider = DeterministicFakeProvider(
        {
            "alpha-v1": ModelResponse(
                tool_calls=(
                    ModelToolCall(
                        call_id="provider-generated-call-id",
                        name="create_ticket",
                        arguments={"title": "Delivery"},
                    ),
                )
            )
        }
    )
    result = _run_immediate(
        compare_models(
            dataset=ModelComparisonDataset(
                dataset_id="tool-cases", dataset_version="v1", samples=(sample,)
            ),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(alpha=provider),
        )
    )

    assert result.targets[0].samples[0].tool_call_correct is True
    assert result.targets[0].task_pass_rate.mean == 1.0


def test_provider_timeout_is_a_sanitized_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def timeout(awaitable, timeout):
        del timeout
        awaitable.close()
        raise TimeoutError("secret timeout detail")

    monkeypatch.setattr(asyncio, "wait_for", timeout)
    result = _run_immediate(
        compare_models(
            dataset=_dataset(with_rag=False),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(
                alpha=DeterministicFakeProvider({"alpha-v1": _response()})
            ),
        )
    )

    row = result.targets[0].samples[0]
    assert row.outcome_status == "PROVIDER_ERROR"
    assert row.failure_category == "timeout"
    assert "secret timeout detail" not in result.model_dump_json()


def test_invalid_json_and_tool_call_outputs_are_reported_not_fabricated() -> None:
    provider = DeterministicFakeProvider(
        {
            "alpha-v1": ModelResponse(content="not json"),
        }
    )
    result = _run_immediate(
        compare_models(
            dataset=_dataset(with_rag=False),
            targets=(ComparisonTarget(provider_id="alpha", model_id="alpha-v1"),),
            providers=_registry(alpha=provider),
            config=ComparisonConfig(trials=1),
        )
    )

    sample = result.targets[0].samples[0]
    assert sample.structured_output_valid is False
    assert sample.assertion_passed is False
    assert sample.task_passed is False
