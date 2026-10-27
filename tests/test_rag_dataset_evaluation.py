from __future__ import annotations

from collections.abc import Coroutine
from typing import Any

import pytest

from agentrix.managed.errors import ModelProviderError
from agentrix.managed.models import (
    ModelRequest,
    ModelResponse,
    RetrievalDocument,
    TokenUsage,
)
from agentrix.managed.providers import DeterministicFakeProvider
from agentrix.rag.evaluation import (
    AnswerEvaluationResult,
    AnswerEvaluationSpec,
    RagDatasetSample,
    RagMetricAggregate,
    evaluate_answer,
    evaluate_rag_dataset,
    evaluate_with_judge,
)


def _run_immediate[Result](coroutine: Coroutine[Any, Any, Result]) -> Result:
    """Run offline provider fixtures without opening Windows' loopback socket pair."""
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    coroutine.close()
    raise AssertionError("mock provider unexpectedly suspended on external work")


def _sample(
    query_id: str,
    ranked: tuple[str, ...],
    relevance: dict[str, int],
    *,
    latency: float | None = None,
    answer: dict[str, object] | None = None,
    expected_citation: str = "policy-a",
) -> RagDatasetSample:
    answer_result = None
    if answer is not None:
        answer_result = evaluate_answer(
            answer,
            (
                RetrievalDocument(
                    document_id="policy-a", content="Refunds within 30 days."
                ),
            ),
            AnswerEvaluationSpec(
                required_fields=("answer", "citations"),
                required_citations=True,
                expected_citation_ids=(expected_citation,),
            ),
        )
    return RagDatasetSample(
        query_id=query_id,
        ranked_document_ids=ranked,
        relevance=relevance,
        retrieval_latency_ms=latency,
        answer_result=answer_result,
    )


def test_dataset_aggregation_tracks_metrics_provenance_and_sample_counts() -> None:
    report = evaluate_rag_dataset(
        dataset_id="refunds",
        dataset_version="2026-01",
        corpus_version="policy-v4",
        k=2,
        samples=(
            _sample(
                "q-1",
                ("policy-a", "policy-b"),
                {"policy-a": 2, "policy-b": 0},
                latency=12.0,
                answer={"answer": "30 days", "citations": ["policy-a"]},
            ),
            _sample(
                "q-2",
                ("policy-b", "policy-a"),
                {"policy-a": 1, "policy-b": 0},
                latency=20.0,
                answer={"answer": "30 days", "citations": ["not-retrieved"]},
                expected_citation="policy-b",
            ),
        ),
    )

    assert report.schema_version == 1
    assert report.dataset_id == "refunds"
    assert report.dataset_version == "2026-01"
    assert report.corpus_version == "policy-v4"
    assert report.sample_count == 2
    assert report.recall_at_k.mean == 1.0
    assert report.precision_at_k.mean == 0.5
    assert report.hit_rate_at_k.mean == 1.0
    assert report.mean_reciprocal_rank.mean == 0.75
    assert report.ndcg_at_k.mean == pytest.approx((1 + 1 / 1.584962500721156) / 2)
    assert report.retrieval_latency_ms.mean == 16.0
    assert report.retrieval_latency_ms.sample_count == 2
    assert report.citation_validity.mean == 0.5
    assert report.citation_validity.sample_count == 2
    assert report.examples[0].citation_valid is True
    assert report.examples[1].citation_valid is False
    assert "30 days" not in report.model_dump_json()
    assert "Refunds within 30 days." not in report.model_dump_json()


def test_dataset_metrics_are_unavailable_without_relevance_or_latency_evidence() -> (
    None
):
    report = evaluate_rag_dataset(
        dataset_id="empty-judgments",
        dataset_version="v1",
        corpus_version="corpus-v1",
        k=3,
        samples=(
            RagDatasetSample(
                query_id="q-1",
                ranked_document_ids=("unjudged",),
                relevance={},
            ),
        ),
    )

    assert report.recall_at_k.status == "UNAVAILABLE"
    assert report.recall_at_k.mean is None
    assert report.recall_at_k.sample_count == 0
    assert report.recall_at_k.unavailable_count == 1
    assert report.retrieval_latency_ms.status == "UNAVAILABLE"
    assert report.citation_validity.status == "UNAVAILABLE"
    assert report.examples[0].answer_passed is None


def test_all_negative_relevance_preserves_defined_zero_metrics() -> None:
    report = evaluate_rag_dataset(
        dataset_id="known-negative",
        dataset_version="v1",
        corpus_version="corpus-v1",
        k=2,
        samples=(
            RagDatasetSample(
                query_id="q-1",
                ranked_document_ids=("irrelevant",),
                relevance={"irrelevant": 0},
            ),
        ),
    )

    assert report.precision_at_k.status == "AVAILABLE"
    assert report.precision_at_k.mean == 0
    assert report.hit_rate_at_k.mean == 0
    assert report.mean_reciprocal_rank.mean == 0
    assert report.recall_at_k.status == "UNAVAILABLE"
    assert report.ndcg_at_k.status == "UNAVAILABLE"


def test_citation_metric_respects_required_citations_and_legacy_result_shape() -> None:
    legacy_result = AnswerEvaluationResult.model_validate(
        {
            "passed": False,
            "evidence_scope": "deterministic_fixture_checks",
            "checks": (
                {
                    "name": "required_citations",
                    "status": "FAIL",
                    "message": "A citation is required.",
                    "observed_count": 0,
                },
                {
                    "name": "supported_citations",
                    "status": "PASS",
                    "message": "Every citation ID was observed.",
                    "observed_count": 0,
                },
            ),
            "retrieved_document_ids": (),
        },
        strict=True,
    )
    report = evaluate_rag_dataset(
        dataset_id="legacy-result",
        dataset_version="v1",
        corpus_version="corpus-v1",
        k=1,
        samples=(
            RagDatasetSample(
                query_id="q-1",
                ranked_document_ids=("doc",),
                relevance={"doc": 1},
                answer_result=legacy_result,
            ),
        ),
    )

    assert report.citation_validity.status == "AVAILABLE"
    assert report.citation_validity.mean == 0


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "AVAILABLE",
            "sample_count": 1,
            "unavailable_count": 0,
            "mean": float("nan"),
            "p50": 1.0,
            "p95": 1.0,
            "p99": 1.0,
            "evidence_scope": "explicit_relevance_labels",
        },
        {
            "status": "AVAILABLE",
            "sample_count": 1,
            "unavailable_count": 0,
            "mean": 0.15,
            "p50": 0.2,
            "p95": 0.1,
            "p99": 0.3,
            "evidence_scope": "explicit_relevance_labels",
        },
        {
            "status": "AVAILABLE",
            "sample_count": 1,
            "unavailable_count": 0,
            "mean": 4.0,
            "p50": 1.0,
            "p95": 2.0,
            "p99": 3.0,
            "evidence_scope": "explicit_relevance_labels",
        },
    ],
)
def test_metric_aggregates_reject_nonfinite_out_of_range_and_unordered_values(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        RagMetricAggregate.model_validate(payload)


def test_dataset_aggregation_rejects_duplicate_queries_and_invalid_k() -> None:
    sample = _sample("q-1", ("policy-a",), {"policy-a": 1})
    with pytest.raises(ValueError, match="unique"):
        evaluate_rag_dataset(
            dataset_id="data",
            dataset_version="v1",
            corpus_version="corpus-v1",
            k=1,
            samples=(sample, sample),
        )
    with pytest.raises(ValueError, match="k"):
        evaluate_rag_dataset(
            dataset_id="data",
            dataset_version="v1",
            corpus_version="corpus-v1",
            k=0,
            samples=(sample,),
        )


@pytest.mark.parametrize(
    ("payload", "expected_error"),
    [
        ('{"score":true,"label":"fully_supported"}', "malformed_judge_response"),
        ('{"score":5,"label":"fully_supported"}', "malformed_judge_response"),
        ('{"score":4,"label":"unsupported"}', "malformed_judge_response"),
        (
            '{"score":4,"label":"fully_supported","secret":"x"}',
            "malformed_judge_response",
        ),
        ('{"score":4,"score":0,"label":"fully_supported"}', "malformed_judge_response"),
    ],
)
def test_groundedness_judge_rejects_malformed_output(
    payload: str, expected_error: str
) -> None:
    provider = DeterministicFakeProvider(
        {"judge-v1": ModelResponse(content=payload, provider_model_id="judge-v1")}
    )
    result = _run_immediate(
        evaluate_with_judge(
            provider=provider,
            provider_id="openai",
            model_id="judge-v1",
            kind="groundedness",
            query="What is the refund period?",
            answer="Refunds are allowed within 30 days.",
            evidence=(
                RetrievalDocument(
                    document_id="policy-a", content="Refunds within 30 days."
                ),
            ),
            dataset_id="refunds",
            dataset_version="v1",
            corpus_version="policy-v1",
        )
    )
    assert result.status == "ERROR"
    assert result.error_category == expected_error
    assert result.score is None
    assert result.raw_response is None


def test_groundedness_judge_records_only_observed_usage_and_opt_in_raw() -> None:
    payload = '{"score":4,"label":"fully_supported"}'
    provider = DeterministicFakeProvider(
        {
            "judge-v1": ModelResponse(
                content=payload,
                provider_model_id="judge-v1-returned",
                usage=TokenUsage(input_tokens=19, output_tokens=9, total_tokens=28),
            )
        }
    )
    result = _run_immediate(
        evaluate_with_judge(
            provider=provider,
            provider_id="ollama",
            model_id="judge-v1",
            kind="groundedness",
            query="What is the refund period?",
            answer="Refunds are allowed within 30 days.",
            evidence=(
                RetrievalDocument(
                    document_id="policy-a", content="Refunds within 30 days."
                ),
            ),
            dataset_id="refunds",
            dataset_version="v1",
            corpus_version="policy-v1",
            retain_raw_response=True,
        )
    )

    assert result.status == "AVAILABLE"
    assert result.score == 4
    assert result.label == "fully_supported"
    assert result.provider_model_id == "judge-v1-returned"
    assert result.usage == TokenUsage(input_tokens=19, output_tokens=9, total_tokens=28)
    assert result.cost_usd is None
    assert result.raw_response == payload
    assert result.rubric_id == "agentrix-groundedness"
    assert result.rubric_version == "1"
    assert result.prompt_version == "agentrix-rag-judge-v1"


def test_judge_success_omits_raw_response_by_default() -> None:
    provider = DeterministicFakeProvider(
        {"judge-v1": ModelResponse(content='{"score":3,"label":"mostly_supported"}')}
    )
    result = _run_immediate(
        evaluate_with_judge(
            provider=provider,
            provider_id="ollama",
            model_id="judge-v1",
            kind="groundedness",
            query="What is the refund period?",
            answer="Refunds are allowed within 30 days.",
            evidence=(
                RetrievalDocument(
                    document_id="policy-a", content="Refunds within 30 days."
                ),
            ),
            dataset_id="refunds",
            dataset_version="v1",
            corpus_version="policy-v1",
        )
    )

    assert result.status == "AVAILABLE"
    assert result.raw_response is None


def test_judge_omits_sampling_controls_for_cross_provider_compatibility() -> None:
    requests: list[ModelRequest] = []

    class CapturingProvider:
        async def generate(self, request: ModelRequest, /) -> ModelResponse:
            requests.append(request)
            return ModelResponse(content='{"score":4,"label":"fully_supported"}')

    result = _run_immediate(
        evaluate_with_judge(
            provider=CapturingProvider(),
            provider_id="gemini",
            model_id="gemini-3.8-flash",
            kind="groundedness",
            query="What is the refund period?",
            answer="Refunds are allowed within 30 days.",
            evidence=(
                RetrievalDocument(
                    document_id="policy-a", content="Refunds within 30 days."
                ),
            ),
            dataset_id="refunds",
            dataset_version="v1",
            corpus_version="policy-v1",
        )
    )

    assert result.status == "AVAILABLE"
    assert len(requests) == 1
    assert requests[0].parameters.temperature is None
    assert requests[0].parameters.max_tokens == 64


def test_judge_provider_failure_is_sanitized_and_no_raw_text_is_saved() -> None:
    class FailedProvider:
        async def generate(self, request, /) -> ModelResponse:
            del request
            raise ModelProviderError(exception_type="SecretProviderException")

    result = _run_immediate(
        evaluate_with_judge(
            provider=FailedProvider(),
            provider_id="local",
            model_id="judge-v1",
            kind="relevance",
            query="What does the policy say?",
            answer="It says 30 days.",
            evidence=(),
            dataset_id="refunds",
            dataset_version="v1",
            corpus_version="policy-v1",
        )
    )

    assert result.status == "ERROR"
    assert result.error_category == "provider_error"
    assert result.raw_response is None
    assert "SecretProviderException" not in result.model_dump_json()


def test_judge_prompt_is_bounded_before_provider_call() -> None:
    provider = DeterministicFakeProvider(
        {"judge-v1": ModelResponse(content='{"score":4,"label":"fully_supported"}')}
    )
    result = _run_immediate(
        evaluate_with_judge(
            provider=provider,
            provider_id="openai",
            model_id="judge-v1",
            kind="groundedness",
            query="q" * (70 * 1024),
            answer="answer",
            evidence=(),
            dataset_id="data",
            dataset_version="v1",
            corpus_version="c1",
        )
    )
    assert result.status == "ERROR"
    assert result.error_category == "invalid_judge_input"


def test_judge_rejects_oversized_text_before_json_serialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentrix.rag.evaluation as evaluation

    provider = DeterministicFakeProvider(
        {"judge-v1": ModelResponse(content='{"score":4,"label":"fully_supported"}')}
    )

    def fail_if_serialized(*args, **kwargs):
        raise AssertionError("oversized text must be rejected before serialization")

    class NoEncodeOversizedText(str):
        def encode(self, *args, **kwargs):
            raise AssertionError("oversized text must be rejected before encoding")

    monkeypatch.setattr(evaluation.json, "dumps", fail_if_serialized)
    result = _run_immediate(
        evaluate_with_judge(
            provider=provider,
            provider_id="openai",
            model_id="judge-v1",
            kind="groundedness",
            query=NoEncodeOversizedText("q" * (70 * 1024)),
            answer="answer",
            evidence=(),
            dataset_id="data",
            dataset_version="v1",
            corpus_version="c1",
        )
    )

    assert result.status == "ERROR"
    assert result.error_category == "invalid_judge_input"
