"""Bounded embedding contracts and a non-semantic deterministic test provider."""

import hashlib
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

MAX_EMBEDDING_DIMENSION = 65_536
MAX_EMBEDDING_BATCH = 128
MAX_EMBEDDING_TEXT_BYTES = 256 * 1024
MAX_EMBEDDING_BATCH_BYTES = 1024 * 1024
MAX_EMBEDDING_RESPONSE_BYTES = 16 * 1024 * 1024
_FAKE_EMBEDDING_CACHE_BYTES = 256 * 1024
_FAKE_EMBEDDING_VALUE_BYTES = 32


class EmbeddingProfile(BaseModel):
    """Versioned vector-space identity; dimensions alone do not identify a model.

    ``provider`` normalization leaves vectors as returned by the provider.
    Model aliases remain the operator's responsibility; use pinned IDs where possible.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    provider: str = Field(min_length=1, max_length=256, pattern=r"^\S+$")
    model_id: str = Field(min_length=1, max_length=256, pattern=r"\S")
    dimension: int = Field(ge=1, le=MAX_EMBEDDING_DIMENSION)
    normalization: Literal["none", "l2", "provider"] = "provider"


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


class EmbeddingProviderError(RuntimeError):
    """Sanitized observed provider failure; contains no raw provider response."""

    def __init__(
        self,
        code: Literal[
            "timeout",
            "rate_limit",
            "authentication",
            "unavailable",
            "provider_error",
        ],
    ) -> None:
        self.code = code
        super().__init__(
            f"Embedding provider request failed ({code}); details omitted."
        )


def validate_embedding_inputs(texts: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(texts, (tuple, list)) or len(texts) > MAX_EMBEDDING_BATCH:
        raise EmbeddingContractError("embedding batch exceeds bounds or is not a batch")
    total = 0
    for text in texts:
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingContractError("embedding input must be non-empty text")
        try:
            size = len(text.encode("utf-8"))
        except UnicodeError:
            raise EmbeddingContractError(
                "embedding input must be valid UTF-8"
            ) from None
        if size > MAX_EMBEDDING_TEXT_BYTES:
            raise EmbeddingContractError("embedding input exceeds the size limit")
        total += size
    if total > MAX_EMBEDDING_BATCH_BYTES:
        raise EmbeddingContractError("embedding batch exceeds the byte limit")
    return tuple(texts)


def validate_embedding_batch(
    values: object, *, count: int, dimension: int
) -> tuple[tuple[float, ...], ...]:
    if not isinstance(values, (list, tuple)) or len(values) != count:
        raise EmbeddingContractError(
            "embedding response count does not match the batch"
        )
    return tuple(validate_embedding(value, dimension=dimension) for value in values)


class RemoteEmbeddings:
    """Synchronous provider base. Calls use finite transport timeouts, no retries.

    Async retriever cancellation cannot kill a running Python thread. Transport
    timeouts bound inactivity, not total wall time or a misbehaving injected client.
    No provider requests occur on construction. Text is sent only on explicit embed.
    """

    def __init__(
        self, *, provider: str, model_id: str, dimension: int, timeout: float
    ) -> None:
        try:
            self._profile = EmbeddingProfile(
                provider=provider, model_id=model_id, dimension=dimension
            )
        except ValueError:
            raise EmbeddingContractError("invalid embedding profile") from None
        if type(timeout) not in (int, float) or not 0.1 <= timeout <= 120:
            raise EmbeddingContractError("embedding timeout must be 0.1 to 120 seconds")
        self._timeout = float(timeout)

    @property
    def profile(self) -> EmbeddingProfile:
        return self._profile

    @property
    def dimension(self) -> int:
        return self._profile.dimension

    @property
    def model_id(self) -> str:
        return self._profile.model_id

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        return self.embed_documents([text])[0]

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        batch = validate_embedding_inputs(texts)
        return self._embed_batch(batch) if batch else ()

    def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        raise NotImplementedError


def configured_embedding_provider(config: Mapping[str, str]) -> EmbeddingProvider:
    """Select explicitly; never infer a real provider from available credentials.

    Real providers require AGENTRIX_EMBEDDING_MODEL and DIMENSION. Credentials
    resolve from their provider-specific environment variable at execution time;
    Ollama models must already be installed.
    """
    choice = config.get("AGENTRIX_EMBEDDING_PROVIDER")
    if choice == "deterministic":
        return DeterministicFakeEmbeddings()
    if choice not in {"openai", "ollama", "gemini", "bedrock"}:
        raise EmbeddingContractError(
            "an explicit embedding provider choice is required"
        )
    try:
        model = config["AGENTRIX_EMBEDDING_MODEL"]
        dimension = int(config["AGENTRIX_EMBEDDING_DIMENSION"])
    except (KeyError, ValueError):
        raise EmbeddingContractError(
            "embedding model and dimension are required"
        ) from None
    if choice == "openai":
        from agentrix.integrations.openai_embeddings import OpenAIEmbeddings

        return OpenAIEmbeddings(model_id=model, dimension=dimension)
    if choice == "gemini":
        from agentrix.integrations.gemini_embeddings import GeminiEmbeddings

        return GeminiEmbeddings(model_id=model, dimension=dimension)
    if choice == "bedrock":
        from agentrix.integrations.bedrock_embeddings import BedrockEmbeddings

        return BedrockEmbeddings(
            model_id=model,
            dimension=dimension,
            region_name=config.get("AGENTRIX_BEDROCK_REGION"),
            profile_name=config.get("AGENTRIX_BEDROCK_PROFILE"),
            auth_mode=config.get("AGENTRIX_BEDROCK_AUTH_MODE"),
        )
    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings

    return OllamaEmbeddings(
        model_id=model,
        dimension=dimension,
        endpoint=config.get("AGENTRIX_OLLAMA_ENDPOINT", "http://127.0.0.1:11434"),
    )


def validate_embedding(values: Sequence[float], *, dimension: int) -> tuple[float, ...]:
    if type(dimension) is not int or not 1 <= dimension <= MAX_EMBEDDING_DIMENSION:
        raise EmbeddingContractError("embedding dimension is outside supported bounds")
    if not isinstance(values, (tuple, list)) or len(values) != dimension:
        raise EmbeddingContractError("embedding dimension does not match its profile")
    if any(type(value) not in (int, float) for value in values):
        raise EmbeddingContractError("embedding values must be finite numbers")
    try:
        finite = all(math.isfinite(value) for value in values)
    except OverflowError:
        finite = False
    if not finite:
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
        # Cache keys are one-way digests so input text is not retained. The
        # component budget bounds vector storage even for large dimensions.
        vector_bytes = dimension * _FAKE_EMBEDDING_VALUE_BYTES + 64
        self._cache_capacity = _FAKE_EMBEDDING_CACHE_BYTES // vector_bytes
        self._embedding_cache: OrderedDict[bytes, tuple[float, ...]] = OrderedDict()
        self._cache_lock = threading.Lock()

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def profile(self) -> EmbeddingProfile:
        return EmbeddingProfile(
            provider="deterministic",
            model_id=self.model_id,
            dimension=self.dimension,
            normalization="l2",
        )

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        return self._embed(text)

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        if len(texts) > MAX_EMBEDDING_BATCH:
            raise EmbeddingContractError("embedding batch exceeds the maximum size")
        return tuple(self._embed(text) for text in texts)

    def _embed(self, text: str) -> tuple[float, ...]:
        if not isinstance(text, str):
            raise EmbeddingContractError("embedding input must be text")
        try:
            encoded = text.encode("utf-8")
        except UnicodeError:
            raise EmbeddingContractError(
                "embedding input must be valid UTF-8"
            ) from None
        if len(encoded) > MAX_EMBEDDING_TEXT_BYTES:
            raise EmbeddingContractError("embedding input exceeds the size limit")
        key = hashlib.sha256(encoded).digest()
        if self._cache_capacity:
            with self._cache_lock:
                cached = self._embedding_cache.get(key)
                if cached is not None:
                    self._embedding_cache.move_to_end(key)
                    return cached

        vector = self._embed_uncached(text)
        if self._cache_capacity:
            with self._cache_lock:
                self._embedding_cache[key] = vector
                self._embedding_cache.move_to_end(key)
                while len(self._embedding_cache) > self._cache_capacity:
                    self._embedding_cache.popitem(last=False)
        return vector

    def _embed_uncached(self, text: str) -> tuple[float, ...]:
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
