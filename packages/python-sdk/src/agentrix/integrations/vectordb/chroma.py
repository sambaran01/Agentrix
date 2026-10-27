"""Optional Chroma adapter; local ephemeral collections are intended for tests."""

import importlib
from collections.abc import Mapping, Sequence
from typing import Any, cast

from agentrix.managed.models import RetrievalDocument
from agentrix.rag.embeddings import EmbeddingProvider

from .base import (
    ManagedVectorRetriever,
    OptionalVectorDependencyError,
    VectorHit,
    VectorIndexProfile,
    VectorStoreConfigurationError,
    _scalar_filter_items,
    embed_seed_documents,
    embedding_profile,
    parse_index_profile,
    validate_seed_documents,
)

_CHROMA_DISTANCE_METRICS = frozenset({"cosine", "l2", "ip"})


def _chromadb() -> Any:
    try:
        return importlib.import_module("chromadb")
    except ImportError:
        raise OptionalVectorDependencyError(
            "Chroma support requires `pip install 'agentrix[chroma]'`."
        ) from None


class ChromaRetriever(ManagedVectorRetriever):
    """Read-only retrieval; injected clients stay caller-owned.

    ``from_documents`` owns and closes its default ephemeral client.
    """

    def __init__(
        self,
        collection: object,
        *,
        embedding_provider: EmbeddingProvider,
        distance_metric: str = "cosine",
        client: object | None = None,
        _owns_client: bool = False,
        index_profile: VectorIndexProfile | None = None,
    ) -> None:
        if distance_metric not in _CHROMA_DISTANCE_METRICS:
            raise VectorStoreConfigurationError(
                "Chroma distance metric must be cosine, l2, or ip"
            )
        if not callable(getattr(collection, "query", None)):
            raise VectorStoreConfigurationError("Chroma collection has no query method")
        self._collection: Any = collection
        self._client = client
        self._owns_client = _owns_client
        self.distance_metric = distance_metric
        super().__init__(
            embedding_provider=embedding_provider,
            metric_identity=f"chroma:{distance_metric}",
            index_profile=index_profile,
            index_id=getattr(collection, "name", None),
        )

    def _load_index_profile(self) -> VectorIndexProfile | None:
        if not hasattr(self._collection, "metadata"):
            return self.index_profile
        metadata = getattr(self._collection, "metadata", None) or {}
        profile = parse_index_profile(metadata.get("agentrix_index_profile"))
        return profile

    @classmethod
    def from_documents(
        cls,
        documents: Sequence[RetrievalDocument],
        *,
        embedding_provider: EmbeddingProvider,
        collection_name: str = "agentrix-rag-fixtures",
        distance_metric: str = "cosine",
        client: object | None = None,
    ) -> "ChromaRetriever":
        if not collection_name or len(collection_name) > 63:
            raise VectorStoreConfigurationError("Chroma collection name is invalid")
        validate_seed_documents(documents)
        if distance_metric not in _CHROMA_DISTANCE_METRICS:
            raise VectorStoreConfigurationError("unsupported Chroma distance metric")
        chromadb = _chromadb()
        active_client: Any = client or chromadb.EphemeralClient()
        profile = VectorIndexProfile(
            index_id=collection_name, embedding=embedding_profile(embedding_provider)
        )
        collection = active_client.get_or_create_collection(
            name=collection_name,
            metadata={
                "hnsw:space": distance_metric,
                "agentrix_index_profile": profile.model_dump_json(),
            },
            embedding_function=None,
        )
        metadata = collection.metadata or {}
        stored = parse_index_profile(metadata.get("agentrix_index_profile"))
        if stored != profile:
            raise VectorStoreConfigurationError(
                "Chroma index profile is missing or conflicts; rebuild the index"
            )
        if documents:
            embeddings = embed_seed_documents(embedding_provider, documents)
            collection.upsert(
                ids=[document.document_id for document in documents],
                documents=[document.content for document in documents],
                metadatas=[
                    _chroma_metadata(document.metadata) for document in documents
                ],
                embeddings=[list(vector) for vector in embeddings],
            )
        return cls(
            collection,
            embedding_provider=embedding_provider,
            distance_metric=distance_metric,
            client=active_client,
            _owns_client=client is None,
            index_profile=profile,
        )

    def _query(
        self,
        *,
        vector: tuple[float, ...],
        top_k: int,
        metadata_filter: dict[str, str | int | float | bool],
    ) -> tuple[VectorHit, ...]:
        where = _chroma_where(metadata_filter)
        result = self._collection.query(
            query_embeddings=[list(vector)],
            n_results=top_k,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        ids = _first_batch(result, "ids")
        contents = _first_batch(result, "documents")
        metadatas = _first_batch(result, "metadatas")
        distances = _first_batch(result, "distances")
        if not (len(ids) == len(contents) == len(metadatas) == len(distances)):
            raise VectorStoreConfigurationError(
                "Chroma returned misaligned result arrays"
            )
        return tuple(
            VectorHit(
                document_id=str(identifier),
                content=content,
                metadata={
                    key: value
                    for key, value in (metadata or {}).items()
                    if key != "_agentrix_empty_metadata"
                },
                raw_score=float(distance),
                score=(
                    1.0 - float(distance)
                    if self.distance_metric == "cosine" and distance is not None
                    else None
                ),
                score_semantics=(
                    "cosine_similarity"
                    if self.distance_metric == "cosine"
                    else "squared_euclidean_distance"
                    if self.distance_metric == "l2"
                    else "provider_native"
                ),
                score_higher_is_better=self.distance_metric == "cosine",
            )
            for identifier, content, metadata, distance in zip(
                ids, contents, metadatas, distances, strict=True
            )
            if isinstance(content, str) and distance is not None
        )

    def close(self) -> None:
        if not self._owns_client:
            return
        close = getattr(self._client, "close", None)
        if callable(close):
            close()


def _first_batch(result: object, key: str) -> list[Any]:
    if not isinstance(result, Mapping):
        raise VectorStoreConfigurationError("Chroma returned an invalid result object")
    batches = result.get(key)
    if not isinstance(batches, Sequence) or not batches:
        return []
    first = batches[0]
    if first is None:
        return []
    if not isinstance(first, Sequence) or isinstance(first, (str, bytes)):
        raise VectorStoreConfigurationError("Chroma returned an invalid result batch")
    return list(first)


def _chroma_where(
    metadata_filter: dict[str, str | int | float | bool],
) -> dict[str, object] | None:
    items = _scalar_filter_items(metadata_filter)
    predicates: list[dict[str, object]] = []
    for key, value in items:
        predicates.append({key: {"$eq": value}})
    if not predicates:
        return None
    if len(predicates) == 1:
        return predicates[0]
    return {"$and": predicates}


def _chroma_metadata(
    metadata: Mapping[str, object],
) -> dict[str, str | int | float | bool]:
    result: dict[str, str | int | float | bool] = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key.strip() or key.startswith("_agentrix_"):
            raise VectorStoreConfigurationError("Chroma metadata key is invalid")
        if type(value) not in (str, int, float, bool):
            raise VectorStoreConfigurationError(
                "Chroma metadata values must be scalar JSON values"
            )
        result[key] = cast(str | int | float | bool, value)
    return result or {"_agentrix_empty_metadata": True}
