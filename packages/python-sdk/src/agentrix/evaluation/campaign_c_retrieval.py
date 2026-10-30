"""Ground-truth mapping and aggregation for Campaign C retrieval evidence."""

from collections.abc import Mapping, Sequence

from agentrix.evaluation.campaign_c import CampaignDataset
from agentrix.rag.evaluation import (
    RagDatasetEvaluation,
    RagDatasetSample,
    evaluate_rag_dataset,
)


def build_relevance_judgments(
    dataset: CampaignDataset,
    source_to_chunk_ids: Mapping[str, Sequence[str]],
) -> dict[str, dict[str, int]]:
    """Map known relevant source documents to persisted chunk identifiers.

    Ambiguous and unanswerable examples with no positive source labels receive
    explicit zero judgments for corpus chunks; tool-only cases are excluded.
    """
    all_sources = {document.document_id for document in dataset.documents}
    if set(source_to_chunk_ids) != all_sources:
        raise ValueError("chunk map must cover every campaign source exactly once")
    chunks = [chunk for ids in source_to_chunk_ids.values() for chunk in ids]
    if any(not item for item in chunks) or len(chunks) != len(set(chunks)):
        raise ValueError("chunk identifiers must be non-empty and unique")
    judgments: dict[str, dict[str, int]] = {}
    for case in dataset.cases:
        if case.category == "tool_calling_correctness":
            continue
        positive = set(case.relevant_document_ids)
        if positive:
            row = {
                chunk_id: 1
                for source_id in positive
                for chunk_id in source_to_chunk_ids[source_id]
            }
        else:
            row = {
                chunk_id: 0
                for chunk_ids in source_to_chunk_ids.values()
                for chunk_id in chunk_ids
            }
        if positive and not row:
            raise ValueError(f"case {case.case_id} has no mapped positive chunks")
        judgments[case.case_id] = row
    return judgments


def evaluate_campaign_rankings(
    dataset: CampaignDataset,
    source_to_chunk_ids: Mapping[str, Sequence[str]],
    rankings: Mapping[str, Sequence[str]],
    latency_by_query_ms: Mapping[str, float],
    *,
    k: int,
    corpus_version: str = "agentrix-campaign-c-v1",
) -> RagDatasetEvaluation:
    judgments = build_relevance_judgments(dataset, source_to_chunk_ids)
    unknown = (set(rankings) | set(latency_by_query_ms)) - set(judgments)
    if unknown:
        raise ValueError(
            f"retrieval evidence contains unknown cases: {sorted(unknown)}"
        )
    samples = [
        RagDatasetSample(
            query_id=case_id,
            ranked_document_ids=tuple(rankings[case_id]),
            # Ranking metrics such as MRR are defined over queries with at
            # least one judged relevant result. Track no-positive retrieval
            # behavior separately instead of scoring it as rank zero.
            relevance=(judgments[case_id] if any(judgments[case_id].values()) else {}),
            retrieval_latency_ms=latency_by_query_ms[case_id],
        )
        for case_id in rankings.keys() & latency_by_query_ms.keys()
    ]
    if len(samples) != len(rankings) or len(samples) != len(latency_by_query_ms):
        raise ValueError("each evaluated case requires ranking and latency evidence")
    return evaluate_rag_dataset(
        dataset_id=dataset.dataset_id,
        dataset_version=dataset.dataset_version,
        corpus_version=corpus_version,
        k=k,
        samples=sorted(samples, key=lambda sample: sample.query_id),
    )
