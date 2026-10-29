"""Optional Amazon Bedrock Titan Text Embeddings V2 adapter."""

from __future__ import annotations

import importlib
import json
from collections.abc import Sequence
from typing import Any, Literal, cast

from agentrix.managed.bedrock_auth import (
    create_session,
    resolve_auth_mode,
    signature_options,
    validate_sdk_auth,
)
from agentrix.managed.errors import ProviderConfigurationError
from agentrix.rag.embeddings import (
    MAX_EMBEDDING_RESPONSE_BYTES,
    EmbeddingContractError,
    EmbeddingProviderError,
    RemoteEmbeddings,
    validate_embedding,
    validate_embedding_inputs,
)

TITAN_TEXT_EMBEDDINGS_V2 = "amazon.titan-embed-text-v2:0"
_TITAN_V2_DIMENSIONS = frozenset({256, 512, 1024})
_MAX_RETRIES = 5


class BedrockEmbeddingDependencyError(ImportError):
    """Raised when the optional AWS SDK extra is missing."""

    def __init__(self) -> None:
        super().__init__("Bedrock embeddings require agentrix[bedrock].")


class BedrockEmbeddings(RemoteEmbeddings):
    """Explicit, lazy Bedrock embeddings using Titan Text Embeddings V2.

    The Bedrock `InvokeModel` contract accepts one text per Titan request, so
    `embed_documents` issues bounded sequential requests and preserves order.
    No credentials or network clients are resolved until an embed method is
    called. An injected client remains caller-owned.
    """

    def __init__(
        self,
        *,
        model_id: str = TITAN_TEXT_EMBEDDINGS_V2,
        dimension: int = 1024,
        region_name: str | None = None,
        profile_name: str | None = None,
        auth_mode: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 0,
        client: object | None = None,
    ) -> None:
        if model_id != TITAN_TEXT_EMBEDDINGS_V2:
            raise EmbeddingContractError(
                "Bedrock embeddings currently support Titan Text Embeddings V2"
            )
        if type(dimension) is not int or dimension not in _TITAN_V2_DIMENSIONS:
            raise EmbeddingContractError(
                "Titan Text Embeddings V2 dimension must be 256, 512, or 1024"
            )
        super().__init__(
            provider="bedrock", model_id=model_id, dimension=dimension, timeout=timeout
        )
        if region_name is not None and (
            not isinstance(region_name, str)
            or not region_name.strip()
            or len(region_name) > 64
            or any(ord(character) < 33 for character in region_name)
        ):
            raise EmbeddingContractError("region_name must be a bounded region ID")
        if profile_name is not None and (
            not isinstance(profile_name, str)
            or not profile_name.strip()
            or len(profile_name) > 128
            or any(ord(character) < 33 for character in profile_name)
        ):
            raise EmbeddingContractError("profile_name must be a bounded profile name")
        if type(max_retries) is not int or not 0 <= max_retries <= _MAX_RETRIES:
            raise EmbeddingContractError("max_retries must be from 0 through 5")
        self._region_name = region_name
        self._profile_name = profile_name
        self._auth_mode = resolve_auth_mode(auth_mode)
        self._max_retries = max_retries
        self._client: Any = client
        self._owns_client = client is None

    @property
    def region_name(self) -> str | None:
        """Configured region, if supplied; no AWS lookup is performed."""
        return self._region_name

    def embed_query(self, text: str, /) -> tuple[float, ...]:
        batch = validate_embedding_inputs([text])
        return self._embed_one(batch[0])

    def embed_documents(self, texts: Sequence[str], /) -> tuple[tuple[float, ...], ...]:
        batch = validate_embedding_inputs(texts)
        return tuple(self._embed_one(text) for text in batch)

    def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        return tuple(self._embed_one(text) for text in texts)

    def _embed_one(self, text: str) -> tuple[float, ...]:
        client = self._get_client()
        if hasattr(client, "meta"):
            validate_sdk_auth(client, self._auth_mode, "invoke_model")
        try:
            response = cast(Any, client).invoke_model(
                modelId=self.model_id,
                contentType="application/json",
                accept="application/json",
                body=json.dumps(
                    {
                        "inputText": text,
                        "dimensions": self.dimension,
                        "normalize": True,
                    },
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8"),
            )
        except Exception as error:
            raise _bedrock_embedding_error(error) from None

        body = response.get("body") if isinstance(response, dict) else None
        if body is None or not callable(getattr(body, "read", None)):
            raise EmbeddingContractError("embedding response body is malformed")
        try:
            raw_body = _read_bounded_body(body)
        except EmbeddingContractError:
            raise
        except Exception as error:
            raise _bedrock_embedding_error(error) from None
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        if not isinstance(raw_body, bytes):
            raise EmbeddingContractError("embedding response body is malformed")
        if len(raw_body) > MAX_EMBEDDING_RESPONSE_BYTES:
            raise EmbeddingContractError("embedding response exceeds size limit")
        try:
            payload = json.loads(raw_body)
        except (ValueError, UnicodeError):
            raise EmbeddingContractError(
                "embedding response is not valid JSON"
            ) from None
        if not isinstance(payload, dict):
            raise EmbeddingContractError("embedding response is malformed")
        return validate_embedding(
            payload.get("embedding", ()), dimension=self.dimension
        )

    def _get_client(self) -> object:
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
            config_module = importlib.import_module("botocore.config")
        except ImportError:
            raise BedrockEmbeddingDependencyError() from None
        try:
            session = create_session(
                boto3,
                self._auth_mode,
                profile=self._profile_name,
                region=self._region_name,
            )
            config = cast(Any, config_module).Config(
                connect_timeout=self._timeout,
                read_timeout=self._timeout,
                ignore_configured_endpoint_urls=True,
                retries={
                    "mode": "standard",
                    "total_max_attempts": self._max_retries + 1,
                },
                **signature_options(self._auth_mode),
            )
            self._client = session.client("bedrock-runtime", config=config)
            try:
                validate_sdk_auth(self._client, self._auth_mode)
            except ProviderConfigurationError:
                self._client.close()
                self._client = None
                raise
        except ProviderConfigurationError:
            raise
        except Exception:
            raise EmbeddingProviderError("provider_error") from None
        return self._client

    def close(self) -> None:
        """Close only the adapter-owned SDK client."""
        if self._owns_client and self._client is not None:
            close = getattr(self._client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            self._client = None


def _bedrock_embedding_error(error: Exception) -> EmbeddingProviderError:
    response = getattr(error, "response", None)
    error_detail = response.get("Error") if isinstance(response, dict) else None
    code = error_detail.get("Code") if isinstance(error_detail, dict) else None
    metadata = response.get("ResponseMetadata") if isinstance(response, dict) else None
    status = metadata.get("HTTPStatusCode") if isinstance(metadata, dict) else None
    if not isinstance(code, str):
        code = ""
    if isinstance(status, str) and status.isdigit():
        status = int(status)
    error_name = type(error).__name__.casefold()
    classification: Literal[
        "timeout", "rate_limit", "authentication", "unavailable", "provider_error"
    ]
    if (
        isinstance(error, TimeoutError)
        or "timeout" in error_name
        or "timedout" in error_name
    ):
        classification = "timeout"
    elif (
        code
        in {
            "AccessDeniedException",
            "ExpiredTokenException",
            "ExpiredToken",
            "InvalidBearerTokenException",
            "IncompleteSignatureException",
            "InvalidAccessKeyId",
            "InvalidClientTokenId",
            "InvalidSignatureException",
            "MissingAuthenticationToken",
            "UnrecognizedClientException",
            "UnauthorizedException",
        }
        or status in (401, 403)
        or error_name
        in {
            "nocredentialserror",
            "partialcredentialserror",
            "credentialretrievalerror",
        }
    ):
        classification = "authentication"
    elif (
        code
        in {
            "ThrottlingException",
            "TooManyRequestsException",
            "ProvisionedThroughputExceededException",
        }
        or status == 429
    ):
        classification = "rate_limit"
    elif type(status) is int and status >= 500:
        classification = "unavailable"
    elif "connection" in error_name or "endpointconnection" in error_name:
        classification = "unavailable"
    else:
        classification = "provider_error"
    return EmbeddingProviderError(classification)


def _read_bounded_body(body: object) -> bytes:
    read = cast(Any, body).read
    chunks = bytearray()
    while len(chunks) <= MAX_EMBEDDING_RESPONSE_BYTES:
        amount = min(64 * 1024, MAX_EMBEDDING_RESPONSE_BYTES + 1 - len(chunks))
        chunk = read(amount)
        if not isinstance(chunk, bytes):
            raise EmbeddingContractError("embedding response body is malformed")
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)
    return bytes(chunks)
