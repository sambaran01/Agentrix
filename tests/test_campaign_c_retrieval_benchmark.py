from __future__ import annotations

from agentrix.evaluation.campaign_c import load_campaign_dataset
from agentrix.evaluation.campaign_c_retrieval import (
    build_relevance_judgments,
    evaluate_campaign_rankings,
)


def _source_to_chunk(dataset) -> dict[str, tuple[str, ...]]:
    return {
        document.document_id: (f"chunk:{document.document_id}",)
        for document in dataset.documents
    }


def test_relevance_judgments_preserve_positive_passages_and_non_rag_cases() -> None:
    dataset = load_campaign_dataset()
    source_chunks = _source_to_chunk(dataset)
    judgments = build_relevance_judgments(dataset, source_chunks)

    factual = next(case for case in dataset.cases if case.case_id == "str-001")
    assert factual.case_id in judgments
    assert set(judgments[factual.case_id]) == {
        f"chunk:{document_id}" for document_id in factual.relevant_document_ids
    }
    assert all(
        case.case_id not in judgments
        for case in dataset.cases
        if case.category == "tool_calling_correctness"
    )
    assert all(
        set(judgments[case.case_id].values()) == {0}
        for case in dataset.cases
        if case.answerability in {"ambiguous", "unanswerable"}
    )


def test_retrieval_evaluation_uses_recorded_rankings_and_ground_truth() -> None:
    dataset = load_campaign_dataset()
    source_chunks = _source_to_chunk(dataset)
    judgments = build_relevance_judgments(dataset, source_chunks)
    factual = next(case for case in dataset.cases if case.case_id == "str-001")
    relevant_chunk = next(iter(judgments[factual.case_id]))
    rankings = {factual.case_id: (relevant_chunk,)}
    latencies = {factual.case_id: 12.5}

    result = evaluate_campaign_rankings(
        dataset,
        source_chunks,
        rankings,
        latencies,
        k=1,
    )

    assert result.sample_count == 1
    assert result.recall_at_k.mean == 1.0
    assert result.precision_at_k.mean == 1.0
    assert result.mean_reciprocal_rank.mean == 1.0
    assert result.ndcg_at_k.mean == 1.0
    assert result.retrieval_latency_ms.mean == 12.5


def test_mrr_uses_positive_judgment_queries_and_keeps_no_positive_as_unavailable() -> (
    None
):
    dataset = load_campaign_dataset()
    source_chunks = _source_to_chunk(dataset)
    judgments = build_relevance_judgments(dataset, source_chunks)
    answerable = next(case for case in dataset.cases if case.case_id == "str-001")
    unanswerable = next(
        case for case in dataset.cases if case.answerability == "unanswerable"
    )
    relevant = next(iter(judgments[answerable.case_id]))
    rankings = {
        answerable.case_id: (relevant,),
        unanswerable.case_id: ("irrelevant-chunk",),
    }
    result = evaluate_campaign_rankings(
        dataset,
        source_chunks,
        rankings,
        {answerable.case_id: 3.0, unanswerable.case_id: 4.0},
        k=10,
    )
    assert result.mean_reciprocal_rank.sample_count == 1
    assert result.mean_reciprocal_rank.unavailable_count == 1
    assert result.mean_reciprocal_rank.mean == 1.0
