"""Optional synchronous embeddings using the official OpenAI SDK."""

import importlib
import json
from typing import Any

from agentrix.rag.embeddings import (
    MAX_EMBEDDING_RESPONSE_BYTES,
    EmbeddingContractError,
    EmbeddingProviderError,
    RemoteEmbeddings,
    validate_embedding_batch,
)

_OPENAI_API_BASE_URL = "https://api.openai.com/v1"


class OpenAIEmbeddings(RemoteEmbeddings):
    """Explicit OpenAI selection. SDK creation is lazy; SDK retries are disabled.

    ``dimension`` validates output; ``request_dimensions`` also requests a reduced
    dimension for models supporting that parameter. Caller-owned clients stay open.
    """

    def __init__(
        self,
        *,
        model_id: str,
        dimension: int,
        timeout: float = 30.0,
        client: object | None = None,
        request_dimensions: bool = False,
    ) -> None:
        super().__init__(
            provider="openai", model_id=model_id, dimension=dimension, timeout=timeout
        )
        if type(request_dimensions) is not bool:
            raise EmbeddingContractError("request_dimensions must be boolean")
        self._client: Any = client
        self._request_dimensions = request_dimensions
        self._owns_client = client is None

    def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        try:
            sdk = importlib.import_module("openai")
        except ImportError:
            raise ImportError("OpenAI embeddings require agentrix[openai].") from None
        try:
            if self._client is None:
                self._client = sdk.OpenAI(
                    base_url=_OPENAI_API_BASE_URL,
                    timeout=self._timeout,
                    max_retries=0,
                )
            client = self._client.with_options(timeout=self._timeout, max_retries=0)
            options: dict[str, object] = (
                {"dimensions": self.dimension} if self._request_dimensions else {}
            )
            with client.embeddings.with_streaming_response.create(
                model=self.model_id,
                input=list(texts),
                encoding_format="float",
                **options,
            ) as response:
                body = bytearray()
                for part in response.iter_bytes():
                    body.extend(part)
                    if len(body) > MAX_EMBEDDING_RESPONSE_BYTES:
                        raise EmbeddingContractError(
                            "embedding response exceeds size limit"
                        )
                payload = json.loads(body)
        except EmbeddingContractError:
            raise
        except sdk.APITimeoutError:
            raise EmbeddingProviderError("timeout") from None
        except sdk.RateLimitError:
            raise EmbeddingProviderError("rate_limit") from None
        except sdk.APIConnectionError:
            raise EmbeddingProviderError("unavailable") from None
        except sdk.APIStatusError as error:
            raise EmbeddingProviderError(
                "unavailable" if error.status_code >= 500 else "provider_error"
            ) from None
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
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise EmbeddingContractError(
                "embedding response count does not match batch"
            )
        ordered: dict[int, object] = {}
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingContractError("embedding response item is invalid")
            index = item.get("index")
            if (
                type(index) is not int
                or not 0 <= index < len(texts)
                or index in ordered
            ):
                raise EmbeddingContractError("embedding response indexes are invalid")
            ordered[index] = item.get("embedding")
        return validate_embedding_batch(
            [ordered[index] for index in range(len(texts))],
            count=len(texts),
            dimension=self.dimension,
        )

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
