"""Optional Gemini embeddings using Google's official Gen AI SDK."""

from __future__ import annotations

import importlib
import os
from collections.abc import Sequence
from typing import Any, cast

from agentrix.rag.embeddings import (
    EmbeddingContractError,
    EmbeddingProviderError,
    RemoteEmbeddings,
    validate_embedding_batch,
    validate_embedding_inputs,
)

MIN_GEMINI_EMBEDDING_DIMENSION = 128
MAX_GEMINI_EMBEDDING_DIMENSION = 3072
_GOOGLE_API_BASE_URL = "https://generativelanguage.googleapis.com"
_GOOGLE_API_VERSION = "v1beta"


class GeminiEmbeddings(RemoteEmbeddings):
    """Gemini retrieval embeddings with distinct query and document task types.

    The vector profile records the configured model and requested dimensions. No
    model is downloaded or client created until an explicit embedding call.
    """

    def __init__(
        self,
        *,
        model_id: str = "gemini-embedding-001",
        dimension: int,
        api_key_env: str = "GEMINI_API_KEY",
        timeout: float = 30.0,
        client: object | None = None,
    ) -> None:
        if (
            type(dimension) is not int
            or not MIN_GEMINI_EMBEDDING_DIMENSION
            <= dimension
            <= MAX_GEMINI_EMBEDDING_DIMENSION
        ):
            raise EmbeddingContractError(
                "Gemini embedding dimension must be between 128 and 3072."
            )
        super().__init__(
            provider="gemini", model_id=model_id, dimension=dimension, timeout=timeout
        )
        if not isinstance(api_key_env, str) or not api_key_env.strip():
            raise EmbeddingContractError(
                "api_key_env must name an environment variable"
            )
        self._api_key_env = api_key_env
        self._client: Any = client
        self._owns_client = client is None

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        batch = validate_embedding_inputs([text])
        return self._embed_with_task(batch, task_type="RETRIEVAL_QUERY")[0]

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        batch = validate_embedding_inputs(texts)
        if not batch:
            return ()
        return self._embed_with_task(batch, task_type="RETRIEVAL_DOCUMENT")

    def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        return self._embed_with_task(texts, task_type="RETRIEVAL_DOCUMENT")

    def _embed_with_task(
        self, texts: tuple[str, ...], *, task_type: str
    ) -> tuple[tuple[float, ...], ...]:
        client = self._client
        api_key: str | None = None
        if client is None:
            api_key = os.environ.get(self._api_key_env)
            if not api_key:
                raise ValueError(
                    f"Set the {self._api_key_env} environment variable to use "
                    "Gemini embeddings."
                )
        sdk = _google_genai()
        if client is None:
            try:
                http_options = cast(Any, sdk).types.HttpOptions(
                    base_url=_GOOGLE_API_BASE_URL,
                    api_version=_GOOGLE_API_VERSION,
                    timeout=max(1, int(self._timeout * 1000)),
                    retry_options=cast(Any, sdk).types.HttpRetryOptions(attempts=1),
                )
                client = cast(Any, sdk).Client(
                    api_key=api_key, http_options=http_options
                )
            except Exception:
                raise EmbeddingProviderError("provider_error") from None
            self._client = client

        try:
            config = cast(Any, sdk).types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=self.dimension,
            )
            raw = cast(Any, client).models.embed_content(
                model=self.model_id,
                contents=list(texts),
                config=config,
            )
        except Exception as error:
            raise _embedding_error(error) from None

        try:
            values = getattr(raw, "embeddings", None)
            if not isinstance(values, (list, tuple)):
                raise EmbeddingContractError("embedding response is malformed")
            vectors: list[object] = []
            for embedding in values:
                vector = getattr(embedding, "values", None)
                if not isinstance(vector, (list, tuple)):
                    raise EmbeddingContractError("embedding response is malformed")
                vectors.append(vector)
            return validate_embedding_batch(
                vectors, count=len(texts), dimension=self.dimension
            )
        except EmbeddingContractError:
            raise
        except Exception:
            raise EmbeddingContractError("embedding response is malformed") from None

    def close(self) -> None:
        """Close only the client created by this adapter."""
        if self._owns_client and self._client is not None:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()
            self._client = None


def _google_genai() -> object:
    try:
        return importlib.import_module("google.genai")
    except ImportError:
        raise ImportError("Gemini embeddings require agentrix[gemini].") from None


def _embedding_error(error: Exception) -> EmbeddingProviderError:
    status = _status_code(error)
    name = type(error).__name__.casefold()
    if isinstance(error, TimeoutError) or "timeout" in name or status in (408, 504):
        return EmbeddingProviderError("timeout")
    if status == 429:
        return EmbeddingProviderError("rate_limit")
    if status is not None and status >= 500:
        return EmbeddingProviderError("unavailable")
    if "connection" in name or "transport" in name:
        return EmbeddingProviderError("unavailable")
    return EmbeddingProviderError("provider_error")


def _status_code(error: Exception) -> int | None:
    for value in (
        getattr(error, "code", None),
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        if type(value) is int and 100 <= value <= 599:
            return value
    return None
