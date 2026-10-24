"""Bounded embedding contracts and a non-semantic deterministic test provider."""

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol

MAX_EMBEDDING_DIMENSION = 65_536
MAX_EMBEDDING_BATCH = 128
MAX_EMBEDDING_TEXT_BYTES = 256 * 1024


class EmbeddingProvider(Protocol):
    """Explicit local embedding interface used by vector-store adapters."""

    @property
    def dimension(self) -> int: ...

    @property
    def model_id(self) -> str: ...

    def embed_query(self, text: str, /) -> tuple[float, ...]: ...

    def embed_documents(
        self, texts: Sequence[str], /
    ) -> tuple[tuple[float, ...], ...]: ...


class EmbeddingContractError(ValueError):
    """Raised when an embedding violates its declared model contract."""


def validate_embedding(values: Sequence[float], *, dimension: int) -> tuple[float, ...]:
    if type(dimension) is not int or not 1 <= dimension <= MAX_EMBEDDING_DIMENSION:
        raise EmbeddingContractError("embedding dimension is outside supported bounds")
    if not isinstance(values, (tuple, list)) or len(values) != dimension:
        raise EmbeddingContractError("embedding dimension does not match its profile")
    if any(type(value) not in (int, float) for value in values):
        raise EmbeddingContractError("embedding values must be finite numbers")
    if any(not math.isfinite(value) for value in values):
        raise EmbeddingContractError("embedding values must be finite numbers")
    return tuple(float(value) for value in values)


class DeterministicFakeEmbeddings:
    """Stable token-hash vectors for tests only; these are not semantic embeddings."""

    def __init__(
        self, *, dimension: int = 32, model_id: str = "agentrix-hash-v1"
    ) -> None:
        if type(dimension) is not int or not 1 <= dimension <= MAX_EMBEDDING_DIMENSION:
            raise EmbeddingContractError(
                "embedding dimension is outside supported bounds"
            )
        if not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 256:
            raise EmbeddingContractError("embedding model identity must be non-empty")
        self._dimension = dimension
        self._model_id = model_id

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_id(self) -> str:
        return self._model_id

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        return self._embed(text)

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        if len(texts) > MAX_EMBEDDING_BATCH:
            raise EmbeddingContractError("embedding batch exceeds the maximum size")
        return tuple(self._embed(text) for text in texts)

    def _embed(self, text: str) -> tuple[float, ...]:
        if not isinstance(text, str):
            raise EmbeddingContractError("embedding input must be text")
        if len(text.encode("utf-8")) > MAX_EMBEDDING_TEXT_BYTES:
            raise EmbeddingContractError("embedding input exceeds the size limit")
        vector = [0.0] * self._dimension
        for token in re.findall(r"[\w]+", text.casefold()):
            digest = hashlib.sha256(f"{self._model_id}\0{token}".encode()).digest()
            index = int.from_bytes(digest[:8], "big") % self._dimension
            sign = 1.0 if digest[8] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm:
            vector = [value / norm for value in vector]
        return validate_embedding(vector, dimension=self._dimension)
