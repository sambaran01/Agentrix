"""Optional Ollama /api/embed adapter; never downloads models."""

import importlib
import json
from typing import Any, Literal
from urllib.parse import urlsplit

from agentrix.rag.embeddings import (
    MAX_EMBEDDING_RESPONSE_BYTES,
    EmbeddingContractError,
    EmbeddingProviderError,
    RemoteEmbeddings,
    validate_embedding_batch,
)


class OllamaEmbeddings(RemoteEmbeddings):
    """Explicit loopback-only Ollama selection with no automatic HTTP retries.

    Positional order follows /api/embed's embeddings array; the API has no
    per-vector index, so provider-side silent permutation cannot be detected.
    """

    def __init__(
        self,
        *,
        model_id: str,
        dimension: int,
        timeout: float = 30.0,
        endpoint: str = "http://127.0.0.1:11434",
        client: object | None = None,
    ) -> None:
        super().__init__(
            provider="ollama", model_id=model_id, dimension=dimension, timeout=timeout
        )
        try:
            url = urlsplit(endpoint)
            valid = (
                url.scheme == "http"
                and url.hostname in {"127.0.0.1", "localhost", "::1"}
                and url.path in {"", "/"}
                and not url.username
                and not url.password
                and not url.query
                and not url.fragment
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise EmbeddingContractError(
                "Ollama endpoint must be a plain loopback HTTP origin"
            )
        self._endpoint = endpoint.rstrip("/")
        self._client: Any = client
        self._owns_client = client is None

    def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        try:
            httpx = importlib.import_module("httpx")
        except ImportError:
            raise ImportError("Ollama embeddings require agentrix[ollama].") from None
        try:
            if self._client is None:
                self._client = httpx.Client(trust_env=False, follow_redirects=False)
            with self._client.stream(
                "POST",
                f"{self._endpoint}/api/embed",
                timeout=self._timeout,
                follow_redirects=False,
                json={"model": self.model_id, "input": list(texts), "truncate": False},
            ) as response:
                if response.status_code != 200:
                    code: Literal["rate_limit", "unavailable", "provider_error"] = (
                        "rate_limit"
                        if response.status_code == 429
                        else "unavailable"
                        if response.status_code >= 500 or response.status_code == 404
                        else "provider_error"
                    )
                    raise EmbeddingProviderError(code)
                body = bytearray()
                for part in response.iter_bytes():
                    body.extend(part)
                    if len(body) > MAX_EMBEDDING_RESPONSE_BYTES:
                        raise EmbeddingContractError(
                            "embedding response exceeds size limit"
                        )
                payload = json.loads(body)
        except (EmbeddingProviderError, EmbeddingContractError):
            raise
        except httpx.TimeoutException:
            raise EmbeddingProviderError("timeout") from None
        except httpx.TransportError:
            raise EmbeddingProviderError("unavailable") from None
        except (ValueError, UnicodeError):
            raise EmbeddingContractError(
                "embedding response is not valid JSON"
            ) from None
        except Exception:
            raise EmbeddingProviderError("provider_error") from None
        if not isinstance(payload, dict) or payload.get("model") != self.model_id:
            raise EmbeddingContractError(
                "embedding response model does not match profile"
            )
        return validate_embedding_batch(
            payload.get("embeddings"),
            count=len(texts),
            dimension=self.dimension,
        )

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
