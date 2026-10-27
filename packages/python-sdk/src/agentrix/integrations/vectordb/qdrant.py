"""Optional Qdrant adapter, including deterministic in-memory test collections."""

import importlib
from collections.abc import Mapping, Sequence
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5

from agentrix.managed.models import RetrievalDocument
from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProvider,
    validate_embedding_batch,
)

from .base import (
    ManagedVectorRetriever,
    OptionalVectorDependencyError,
    ScoreSemantics,
    VectorHit,
    VectorIndexProfile,
    VectorStoreConfigurationError,
    _scalar_filter_items,
    embed_seed_documents,
    embedding_profile,
    parse_index_profile,
    validate_seed_documents,
)


def _qdrant() -> tuple[Any, Any]:
    try:
        module = cast(Any, importlib.import_module("qdrant_client"))
        models = cast(Any, importlib.import_module("qdrant_client.models"))
    except ImportError:
        raise OptionalVectorDependencyError(
            "Qdrant support requires `pip install 'agentrix[qdrant]'`."
        ) from None
    return module.QdrantClient, models


def ensure_qdrant_available() -> None:
    """Fail before upstream work when the optional Qdrant client is absent."""
    _qdrant()


class QdrantRetriever(ManagedVectorRetriever):
    """Query a Qdrant collection through the common managed retriever contract."""

    def __init__(
        self,
        client: object,
        collection_name: str,
        *,
        embedding_provider: EmbeddingProvider,
        metric_identity: str = "collection-configured",
        owns_client: bool = False,
        index_profile: VectorIndexProfile | None = None,
    ) -> None:
        if not collection_name or len(collection_name) > 255:
            raise VectorStoreConfigurationError("Qdrant collection name is invalid")
        if not callable(getattr(client, "query_points", None)):
            raise VectorStoreConfigurationError(
                "Qdrant client has no query_points method"
            )
        self._client: Any = client
        self._collection_name = collection_name
        self._owns_client = owns_client
        if metric_identity == "cosine":
            self._score_semantics: ScoreSemantics = "cosine_similarity"
            self._score_higher_is_better: bool | None = True
        elif metric_identity == "dot":
            self._score_semantics = "dot_product"
            self._score_higher_is_better = True
        elif metric_identity == "euclid":
            self._score_semantics = "euclidean_distance"
            self._score_higher_is_better = False
        else:
            self._score_semantics = "provider_native"
            self._score_higher_is_better = None
        super().__init__(
            embedding_provider=embedding_provider,
            metric_identity=f"qdrant:{metric_identity}",
            index_profile=index_profile,
            index_id=collection_name,
        )

    def _load_index_profile(self) -> VectorIndexProfile | None:
        if not callable(getattr(self._client, "get_collection", None)):
            return self.index_profile
        info = self._client.get_collection(self._collection_name)
        metadata = getattr(getattr(info, "config", None), "metadata", None) or {}
        profile = parse_index_profile(metadata.get("agentrix_index_profile"))
        return profile

    @classmethod
    def from_documents(
        cls,
        documents: Sequence[RetrievalDocument],
        *,
        embedding_provider: EmbeddingProvider,
        collection_name: str = "agentrix-rag-fixtures",
        distance: str = "COSINE",
        client: object | None = None,
    ) -> "QdrantRetriever":
        _qdrant()
        if not collection_name or len(collection_name) > 255:
            raise VectorStoreConfigurationError("Qdrant collection name is invalid")
        validate_seed_documents(documents)
        if distance not in {"COSINE", "DOT", "EUCLID"}:
            raise VectorStoreConfigurationError("unsupported Qdrant distance setting")
        embedding_profile(embedding_provider)
        vectors = (
            embed_seed_documents(embedding_provider, documents) if documents else ()
        )
        return cls.from_embeddings(
            documents,
            embeddings=vectors,
            embedding_provider=embedding_provider,
            collection_name=collection_name,
            distance=distance,
            client=client,
        )

    @classmethod
    def from_embeddings(
        cls,
        documents: Sequence[RetrievalDocument],
        *,
        embeddings: Sequence[Sequence[float]],
        embedding_provider: EmbeddingProvider,
        collection_name: str = "agentrix-rag-fixtures",
        distance: str = "COSINE",
        client: object | None = None,
    ) -> "QdrantRetriever":
        """Create an index from explicit, precomputed vectors without provider calls."""
        QdrantClient, models = _qdrant()
        if not collection_name or len(collection_name) > 255:
            raise VectorStoreConfigurationError("Qdrant collection name is invalid")
        validate_seed_documents(documents)
        if distance not in {"COSINE", "DOT", "EUCLID"}:
            raise VectorStoreConfigurationError("unsupported Qdrant distance setting")
        try:
            vectors = validate_embedding_batch(
                embeddings, count=len(documents), dimension=embedding_provider.dimension
            )
        except EmbeddingContractError as error:
            raise VectorStoreConfigurationError(str(error)) from None
        profile = VectorIndexProfile(
            index_id=collection_name, embedding=embedding_profile(embedding_provider)
        )
        active_client: Any = (
            client if client is not None else QdrantClient(location=":memory:")
        )
        collection_created = False
        try:
            active_client.create_collection(
                collection_name=collection_name,
                vectors_config=models.VectorParams(
                    size=embedding_provider.dimension,
                    distance=getattr(models.Distance, distance),
                ),
                metadata={"agentrix_index_profile": profile.model_dump(mode="json")},
            )
            collection_created = True
            if documents:
                points = [
                    models.PointStruct(
                        id=str(
                            uuid5(NAMESPACE_URL, f"agentrix:{document.document_id}")
                        ),
                        vector=list(vector),
                        payload={
                            "agentrix_document_id": document.document_id,
                            "agentrix_content": document.content,
                            "agentrix_metadata": dict(document.metadata),
                            "agentrix_version": document.version,
                        },
                    )
                    for document, vector in zip(documents, vectors, strict=True)
                ]
                active_client.upsert(collection_name=collection_name, points=points)
        except Exception:
            if collection_created:
                delete_collection = getattr(active_client, "delete_collection", None)
                if callable(delete_collection):
                    try:
                        delete_collection(collection_name=collection_name)
                    except Exception:
                        pass
            if client is None:
                close = getattr(active_client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            raise
        return cls(
            active_client,
            collection_name,
            embedding_provider=embedding_provider,
            metric_identity=distance.casefold(),
            owns_client=client is None,
            index_profile=profile,
        )

    def _query(
        self,
        *,
        vector: tuple[float, ...],
        top_k: int,
        metadata_filter: dict[str, str | int | float | bool],
    ) -> tuple[VectorHit, ...]:
        _, models = _qdrant()
        items = _scalar_filter_items(metadata_filter)
        query_filter = (
            models.Filter(
                must=[
                    models.FieldCondition(
                        key=f"agentrix_metadata.{key}",
                        match=models.MatchValue(value=value),
                    )
                    for key, value in items
                ]
            )
            if items
            else None
        )
        response = self._client.query_points(
            collection_name=self._collection_name,
            query=list(vector),
            query_filter=query_filter,
            limit=top_k,
            with_payload=True,
        )
        points = getattr(response, "points", None)
        if not isinstance(points, Sequence):
            raise VectorStoreConfigurationError(
                "Qdrant returned an invalid result page"
            )
        hits: list[VectorHit] = []
        for point in points:
            payload = getattr(point, "payload", None)
            if not isinstance(payload, Mapping):
                raise VectorStoreConfigurationError(
                    "Qdrant result has no document payload"
                )
            metadata = payload.get("agentrix_metadata", {})
            if not isinstance(metadata, Mapping):
                raise VectorStoreConfigurationError(
                    "Qdrant document metadata is invalid"
                )
            score = float(point.score)
            hits.append(
                VectorHit(
                    document_id=str(payload.get("agentrix_document_id", point.id)),
                    content=payload.get("agentrix_content", ""),
                    metadata=metadata,
                    raw_score=score,
                    score=score,
                    score_semantics=self._score_semantics,
                    score_higher_is_better=self._score_higher_is_better,
                    version=(
                        payload.get("agentrix_version")
                        if isinstance(payload.get("agentrix_version"), str)
                        else None
                    ),
                )
            )
        return tuple(hits)

    def close(self) -> None:
        if self._owns_client:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()
