"""Shared read-only vector-store adapter and score contracts."""

import asyncio
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from agentrix.managed.models import (
    MAX_MANAGED_PAYLOAD_BYTES,
    RetrievalDocument,
    RetrievalRequest,
    RetrievalResponse,
    to_json_object,
)
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProfile,
    EmbeddingProvider,
    RemoteEmbeddings,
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


class VectorIndexProfile(BaseModel):
    """Persist alongside an index; pgvector callers supply this recorded manifest.

    This is a compatibility assertion, not authenticated proof of index provenance.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    index_id: str = Field(min_length=1, max_length=256)
    embedding: EmbeddingProfile


def embedding_profile(provider: EmbeddingProvider) -> EmbeddingProfile:
    profile = getattr(provider, "profile", None)
    if isinstance(profile, EmbeddingProfile):
        try:
            if (
                profile.model_id != provider.model_id
                or profile.dimension != provider.dimension
            ):
                raise ValueError
        except Exception:
            raise VectorStoreConfigurationError(
                "embedding provider profile conflicts with its declared contract"
            ) from None
        return profile
    if profile is not None:
        raise VectorStoreConfigurationError("invalid embedding profile")
    try:
        return EmbeddingProfile(
            provider="custom",
            model_id=provider.model_id,
            dimension=provider.dimension,
            normalization="none",
        )
    except ValueError:
        raise VectorStoreConfigurationError("invalid embedding profile") from None


def parse_index_profile(value: object) -> VectorIndexProfile | None:
    if value is None:
        return None
    try:
        if isinstance(value, str):
            if len(value.encode("utf-8")) > 4096:
                raise ValueError
            return VectorIndexProfile.model_validate_json(value)
        return VectorIndexProfile.model_validate(value)
    except ValueError:
        raise VectorStoreConfigurationError("invalid vector index profile") from None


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
        index_profile: VectorIndexProfile | None = None,
        index_id: str | None = None,
    ) -> None:
        if not isinstance(metric_identity, str) or not metric_identity.strip():
            raise VectorStoreConfigurationError("vector metric identity is required")
        self.embedding_provider = embedding_provider
        self.metric_identity = metric_identity
        self.index_profile = index_profile
        self._index_id = index_id
        if index_profile is not None:
            self._validate_index_profile(index_profile)

    def _load_index_profile(self) -> VectorIndexProfile | None:
        return self.index_profile

    def _validate_index_profile(self, profile: VectorIndexProfile | None) -> None:
        if profile is None:
            if isinstance(self.embedding_provider, RemoteEmbeddings):
                raise VectorStoreConfigurationError(
                    "real embeddings require a recorded vector index profile"
                )
            return
        if (
            profile.embedding != embedding_profile(self.embedding_provider)
            or (self._index_id is not None and profile.index_id != self._index_id)
            or (self.index_profile is not None and profile != self.index_profile)
        ):
            raise VectorStoreConfigurationError(
                "vector index embedding profile conflict"
            )

    async def search(self, request: RetrievalRequest, /) -> RetrievalResponse:
        return await asyncio.to_thread(self._search_sync, request)

    def _search_sync(self, request: RetrievalRequest) -> RetrievalResponse:
        try:
            self._validate_index_profile(self._load_index_profile())
        except VectorStoreConfigurationError:
            raise
        except Exception:
            raise VectorStoreError("vector index profile lookup failed") from None
        if isinstance(self.embedding_provider, RemoteEmbeddings) and (
            request.query_embedding is not None
            and request.embedding_model != self.embedding_provider.model_id
        ):
            raise VectorStoreConfigurationError(
                "caller-supplied query embedding must identify the registered model"
            )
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
