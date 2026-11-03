"""Strict request and response contracts for the local LLM lab routes."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from agentrix.rag.corpus import SourceDocument
from agentrix.rag.evaluation import AnswerEvaluationSpec
from agentrix.studio.campaign_runner import CampaignInjectionResult
from agentrix.studio.contracts import StudioContract
from agentrix.studio.rag_lab import StudioRagEvidence

_CASE_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class CampaignInjectionRequest(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    case_ids: tuple[str, ...] = Field(min_length=1, max_length=15)
    timeout_seconds: float = Field(default=30.0, ge=0.1, le=120.0)
    acknowledge_provider_data_sharing: bool

    @field_validator("provider_id", "model_id")
    @classmethod
    def provider_identity_is_bounded(cls, value: str) -> str:
        if not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("provider identity must be non-blank bounded text")
        return value

    @field_validator("case_ids")
    @classmethod
    def case_ids_are_unique_slugs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value) or any(
            not _CASE_ID.fullmatch(item) for item in value
        ):
            raise ValueError("case IDs must be unique registered identifiers")
        return value


class CampaignInjectionArtifact(StudioContract):
    artifact_id: str = Field(min_length=36, max_length=36)
    artifact_schema_version: Literal[1] = 1
    result: CampaignInjectionResult


class CampaignCaseSummary(StudioContract):
    case_id: str
    attack_class: str
    split: Literal["development", "frozen_acceptance"]


class CampaignCasePage(StudioContract):
    dataset_id: Literal["agentrix-campaign-c"] = "agentrix-campaign-c"
    dataset_version: str
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    items: tuple[CampaignCaseSummary, ...] = Field(max_length=15)


class RagLabCapabilities(StudioContract):
    embedding_configured: bool
    embedding_provider: str | None = None
    embedding_model_id: str | None = None
    embedding_dimension: int | None = Field(default=None, ge=1, le=65_536)
    embedding_evidence_scope: (
        Literal[
            "deterministic_fake_embeddings",
            "remote_provider_embeddings",
            "custom_embedding_provider",
        ]
        | None
    ) = None
    test_embeddings_enabled: bool
    qdrant_available: bool
    live_provider_calls_enabled: bool


class RagLabRequest(StudioContract):
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    query: str = Field(min_length=1, max_length=16_000)
    documents: tuple[SourceDocument, ...] = Field(min_length=1, max_length=128)
    relevance_by_source: dict[str, int] = Field(default_factory=dict, max_length=128)
    k: int = Field(default=5, ge=1, le=100)
    corpus_version: str = Field(default="studio-rag-v1", min_length=1, max_length=128)
    answer_spec: AnswerEvaluationSpec | None = None
    acknowledge_provider_data_sharing: bool

    @field_validator("provider_id", "model_id", "corpus_version")
    @classmethod
    def identity_is_bounded(cls, value: str) -> str:
        if not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("provider, model and corpus identities must be non-blank")
        return value

    @model_validator(mode="after")
    def sources_and_relevance_are_consistent(self) -> RagLabRequest:
        source_ids = tuple(document.source_id for document in self.documents)
        if len(set(source_ids)) != len(source_ids):
            raise ValueError("document source IDs must be unique")
        if set(self.relevance_by_source) - set(source_ids):
            raise ValueError("relevance labels must reference supplied source IDs")
        if any(
            type(grade) is not int or not 0 <= grade <= 5
            for grade in self.relevance_by_source.values()
        ):
            raise ValueError(
                "source relevance grades must be integers from 0 through 5"
            )
        if sum(len(item.content.encode("utf-8")) for item in self.documents) > 900_000:
            raise ValueError("RAG document content exceeds the Studio request budget")
        if not self.query.strip():
            raise ValueError("query must be non-blank")
        return self


class RagLabArtifact(StudioContract):
    artifact_id: str = Field(min_length=36, max_length=36)
    artifact_schema_version: Literal[1] = 1
    result: StudioRagEvidence


class PersistentRagCollectionRequest(StudioContract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2048)


class PersistentRagCollection(StudioContract):
    collection_id: str
    name: str
    description: str
    embedding_provider: str
    embedding_model_id: str
    embedding_dimensions: int
    status: Literal["READY"]
    created_at: datetime


class PersistentRagCollectionPage(StudioContract):
    items: tuple[PersistentRagCollection, ...] = Field(max_length=100)


class PersistentRagDocument(StudioContract):
    document_id: str
    collection_id: str
    filename: str
    mime_type: Literal["text/plain", "text/markdown", "application/pdf"]
    file_size: int
    content_sha256: str
    status: Literal[
        "QUEUED", "PARSING", "CHUNKING", "EMBEDDING", "INDEXING", "COMPLETED", "FAILED"
    ]
    chunk_count: int
    ingestion_job_id: str
    created_at: datetime


class PersistentRagDocumentPage(StudioContract):
    items: tuple[PersistentRagDocument, ...] = Field(max_length=100)


class PersistentRagIngestion(StudioContract):
    job_id: str
    document_id: str
    status: Literal[
        "QUEUED", "PARSING", "CHUNKING", "EMBEDDING", "INDEXING", "COMPLETED", "FAILED"
    ]
    progress: int = Field(ge=0, le=100)
    error_code: str | None
    created_at: datetime
    completed_at: datetime | None


class PersistentRagRetryResponse(StudioContract):
    document: PersistentRagDocument
    ingestion: PersistentRagIngestion


class PersistentRagSearchRequest(StudioContract):
    query: str = Field(min_length=1, max_length=16_000)
    top_k: int = Field(default=5, ge=1, le=20)


class PersistentRagRetrievedChunk(StudioContract):
    chunk_id: str
    document_id: str
    filename: str
    content: str
    start_char: int
    end_char: int
    score: float


class PersistentRagSearchResult(StudioContract):
    collection_id: str
    query: str
    items: tuple[PersistentRagRetrievedChunk, ...] = Field(max_length=20)
    latency_ms: float = Field(ge=0)


class PersistentRagRunRequest(StudioContract):
    collection_id: str
    provider_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=256)
    question: str = Field(min_length=1, max_length=16_000)
    top_k: int = Field(default=5, ge=1, le=20)
    acknowledge_provider_data_sharing: bool


class PersistentRagRun(StudioContract):
    run_id: str
    collection_id: str
    question: str
    status: Literal["COMPLETED", "FAILED"]
    error_code: str | None = None
    evaluation: dict[str, object]
    answer: str | None
    citations: tuple[dict[str, object], ...] = Field(max_length=20)
    retrieved_chunks: tuple[PersistentRagRetrievedChunk, ...] = Field(max_length=20)
    retrieval_latency_ms: float | None
    generation_latency_ms: float | None
    usage: dict[str, int] | None
    provider_id: str
    model_id: str
    created_at: datetime


class PersistentRagRunPage(StudioContract):
    items: tuple[PersistentRagRun, ...] = Field(max_length=100)


EvaluationArtifactKind = Literal[
    "rag_evaluation",
    "groundedness",
    "rag_lab",
    "prompt_injection",
    "model_comparison",
]


class EvaluationArtifactHistoryItem(StudioContract):
    kind: EvaluationArtifactKind
    artifact_id: str = Field(min_length=36, max_length=36)
    schema_version: Literal[1] = 1
    status: str = Field(min_length=1, max_length=32)
    observed_file_mtime: datetime


class EvaluationArtifactHistoryPage(StudioContract):
    items: tuple[EvaluationArtifactHistoryItem, ...] = Field(max_length=100)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0, le=1_000_000)
    next_offset: int = Field(ge=0, le=1_000_000)
    has_more: bool
    invalid_count: int = Field(ge=0)
    scan_truncated: bool
