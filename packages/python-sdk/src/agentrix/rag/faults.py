"""Typed constructors for deterministic scenario retrieval-fault declarations."""

from collections.abc import Sequence
from enum import StrEnum

from agentrix.scenarios.models import Fault, RetrievalFaultTransform


class RetrievalFaultBehavior(StrEnum):
    EMPTY = "empty_results"
    PARTIAL = "partial_results"
    TIMEOUT = "retrieval_timeout"
    CONNECTION_FAILURE = "connection_failure"
    INCREASED_LATENCY = "increased_latency"
    DUPLICATE_DOCUMENTS = "duplicate_documents"
    STALE_DOCUMENTS = "stale_document"
    IRRELEVANT_INJECTION = "irrelevant_document_injection"
    CONTRADICTORY_INJECTION = "contradictory_document_injection"
    SCORE_PERTURBATION = "score_perturbation"
    RESULT_REORDERING = "result_reordering"
    METADATA_OMISSION = "metadata_omission"
    MISSING_CITATIONS = "missing_citation_identifiers"
    TRUNCATED_CONTENT = "truncated_document_content"
    EMBEDDING_DIMENSION_MISMATCH = "embedding_dimension_mismatch"


def retrieval_fault(
    target: str,
    occurrence: int,
    behavior: RetrievalFaultBehavior | str,
    *,
    seed: int = 0,
    transforms: Sequence[RetrievalFaultTransform] = (),
    latency_ms: int = 100,
) -> Fault:
    """Build one validated retriever fault; transforms compose in listed order."""
    if not isinstance(behavior, RetrievalFaultBehavior):
        behavior = RetrievalFaultBehavior(behavior)
    return Fault(
        target_type="retriever",
        target=target,
        occurrence=occurrence,
        behavior=behavior.value,
        seed=seed,
        transforms=list(transforms),
        latency_ms=latency_ms,
    )
