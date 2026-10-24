"""Deterministic RAG datasets and evidence-based evaluation helpers."""

from agentrix.rag.datasets import (
    POLICY_DOCUMENTS,
    POLICY_QUERIES,
    RetrievalQueryFixture,
    policy_fixture_retriever,
)
from agentrix.rag.embeddings import (
    DeterministicFakeEmbeddings,
    EmbeddingContractError,
    EmbeddingProvider,
    validate_embedding,
)
from agentrix.rag.evaluation import (
    AnswerCheck,
    AnswerEvaluationResult,
    AnswerEvaluationSpec,
    RetrievalMetrics,
    evaluate_answer,
    evaluate_retrieval,
)
from agentrix.rag.faults import RetrievalFaultBehavior, retrieval_fault
from agentrix.rag.reports import (
    RagComparisonError,
    RagEvidenceComparison,
    RagRegressionReport,
    compare_rag_evidence,
    read_rag_report,
    write_rag_report,
)

__all__ = [
    "AnswerCheck",
    "AnswerEvaluationResult",
    "AnswerEvaluationSpec",
    "DeterministicFakeEmbeddings",
    "EmbeddingContractError",
    "EmbeddingProvider",
    "POLICY_DOCUMENTS",
    "POLICY_QUERIES",
    "RagComparisonError",
    "RagEvidenceComparison",
    "RagRegressionReport",
    "RetrievalFaultBehavior",
    "RetrievalMetrics",
    "RetrievalQueryFixture",
    "compare_rag_evidence",
    "evaluate_answer",
    "evaluate_retrieval",
    "policy_fixture_retriever",
    "read_rag_report",
    "retrieval_fault",
    "validate_embedding",
    "write_rag_report",
]
