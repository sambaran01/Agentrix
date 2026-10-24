"""Shared read-only vector-store adapter and score contracts."""

import asyncio
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from agentrix.managed.models import (
    MAX_MANAGED_PAYLOAD_BYTES,
    RetrievalDocument,
    RetrievalRequest,
    RetrievalResponse,
    to_json_object,
)
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProvider,
    validate_embedding,
)

type ScoreSemantics = Literal[
    "cosine_distance",
    "euclidean_distance",
    "squared_euclidean_distance",
    "cosine_similarity",
    "dot_product",
    "provider_native",
]


class VectorStoreError(RuntimeError):
    """Sanitized vector-store operation failure."""


class VectorStoreConfigurationError(ValueError):
    """Invalid vector-store configuration or unsupported store behavior."""


class OptionalVectorDependencyError(ImportError):
    """Raised when an optional vector adapter dependency is not installed."""


_METADATA_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")


def validate_seed_documents(documents: Sequence[RetrievalDocument]) -> None:
    if len(documents) > 128:
        raise VectorStoreConfigurationError(
            "vector adapter seed batch exceeds the 128-document limit"
        )
    identifiers = [document.document_id for document in documents]
    if len(set(identifiers)) != len(identifiers):
        raise VectorStoreConfigurationError(
            "vector adapter seed document identifiers must be unique"
        )
    if any(
        len(document.document_id.encode("utf-8")) > 256
        or len(document.content.encode("utf-8")) > MAX_MANAGED_PAYLOAD_BYTES
        for document in documents
    ):
        raise VectorStoreConfigurationError(
            "vector adapter seed document exceeds a size limit"
        )


def embed_seed_documents(
    provider: EmbeddingProvider, documents: Sequence[RetrievalDocument]
) -> tuple[tuple[float, ...], ...]:
    try:
        embeddings = provider.embed_documents(tuple(item.content for item in documents))
        if len(embeddings) != len(documents):
            raise EmbeddingContractError(
                "embedding provider returned a different batch length"
            )
        return tuple(
            validate_embedding(values, dimension=provider.dimension)
            for values in embeddings
        )
    except EmbeddingContractError as error:
        raise VectorStoreConfigurationError(str(error)) from None


@dataclass(frozen=True, slots=True)
class VectorHit:
    document_id: str
    content: str
    metadata: Mapping[str, object]
    raw_score: float | None
    score: float | None
    score_semantics: ScoreSemantics
    score_higher_is_better: bool | None
    version: str | None = None


class ManagedVectorRetriever:
    """Run vector search as an existing Agentrix registered retriever."""

    def __init__(
        self,
        *,
        embedding_provider: EmbeddingProvider,
        metric_identity: str,
    ) -> None:
        if not isinstance(metric_identity, str) or not metric_identity.strip():
            raise VectorStoreConfigurationError("vector metric identity is required")
        self.embedding_provider = embedding_provider
        self.metric_identity = metric_identity

    async def search(self, request: RetrievalRequest, /) -> RetrievalResponse:
        return await asyncio.to_thread(self._search_sync, request)

    def _search_sync(self, request: RetrievalRequest) -> RetrievalResponse:
        if request.embedding_model is not None and (
            request.embedding_model != self.embedding_provider.model_id
        ):
            raise VectorStoreConfigurationError(
                "query embedding model does not match the registered provider"
            )
        try:
            embedding = (
                self.embedding_provider.embed_query(request.query)
                if request.query_embedding is None
                else request.query_embedding
            )
            vector = validate_embedding(
                embedding, dimension=self.embedding_provider.dimension
            )
        except EmbeddingContractError as error:
            raise VectorStoreConfigurationError(str(error)) from None
        metadata_filter = _validate_metadata_filter(request.metadata_filter)
        try:
            hits = self._query(
                vector=vector,
                top_k=request.top_k,
                metadata_filter=metadata_filter,
            )
            documents = tuple(_as_document(hit) for hit in hits)
            return RetrievalResponse(documents=documents)
        except (VectorStoreConfigurationError, VectorStoreError):
            raise
        except Exception:
            raise VectorStoreError("vector store query failed") from None

    def _query(
        self,
        *,
        vector: tuple[float, ...],
        top_k: int,
        metadata_filter: dict[str, str | int | float | bool],
    ) -> tuple[VectorHit, ...]:
        raise NotImplementedError


def _validate_metadata_filter(
    value: Mapping[str, object] | None,
) -> dict[str, str | int | float | bool]:
    if value is None:
        return {}
    if len(value) > 32:
        raise VectorStoreConfigurationError("metadata filter has too many fields")
    result: dict[str, str | int | float | bool] = {}
    for key, item in value.items():
        if (
            not isinstance(key, str)
            or not _METADATA_KEY.fullmatch(key)
            or key.startswith(("$", "_agentrix_"))
        ):
            raise VectorStoreConfigurationError("metadata filter key is invalid")
        if type(item) not in (str, int, float, bool):
            raise VectorStoreConfigurationError(
                "only scalar metadata equality filters are supported"
            )
        if isinstance(item, float) and not math.isfinite(item):
            raise VectorStoreConfigurationError("metadata filter must be finite JSON")
        result[key] = cast(str | int | float | bool, item)
    return result


def _as_document(hit: VectorHit) -> RetrievalDocument:
    if not hit.document_id or len(hit.document_id.encode("utf-8")) > 256:
        raise VectorStoreError("vector store returned an invalid document identifier")
    if len(hit.content.encode("utf-8")) > 256 * 1024:
        raise VectorStoreError("vector store document exceeds the payload limit")
    if hit.raw_score is not None and not math.isfinite(hit.raw_score):
        raise VectorStoreError("vector store returned a non-finite score")
    if hit.score is not None and not math.isfinite(hit.score):
        raise VectorStoreError("vector store returned a non-finite normalized score")
    return RetrievalDocument(
        document_id=hit.document_id,
        content=hit.content,
        metadata=to_json_object(dict(hit.metadata)),
        score=hit.score,
        raw_score=hit.raw_score,
        score_semantics=hit.score_semantics,
        score_higher_is_better=hit.score_higher_is_better,
        version=hit.version,
    )


def _scalar_filter_items(
    metadata_filter: dict[str, str | int | float | bool],
) -> tuple[tuple[str, str | int | float | bool], ...]:
    return tuple(sorted(metadata_filter.items()))
