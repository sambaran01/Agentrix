"""Trusted local configuration for the optional Studio API."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from agentrix.rag.embeddings import EmbeddingProvider
from agentrix.studio.operator_session import validate_loopback_coordinator_url
from agentrix.studio.providers import StudioProviderBinding

DEFAULT_ALLOWED_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
    "http://127.0.0.1:8765",
    "http://localhost:8765",
)
MAX_STUDIO_PROVIDER_ROWS = 64
DEFAULT_PROVIDER_ROWS = 6
MAX_CUSTOM_PROVIDER_BINDINGS = MAX_STUDIO_PROVIDER_ROWS - DEFAULT_PROVIDER_ROWS


@dataclass(frozen=True, slots=True)
class StudioSettings:
    """Server-owner settings; no setting is populated from browser input."""

    scenario_directory: Path = Path("scenarios")
    runs_directory: Path = Path(".agentrix/runs")
    recordings_directory: Path = Path(".agentrix/recordings")
    artifacts_directory: Path = Path(".agentrix/studio")
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    providers: tuple[StudioProviderBinding, ...] | None = None
    request_body_limit_bytes: int = 1024 * 1024
    max_concurrent_operations: int = 2
    operation_timeout_seconds: float = 60.0
    allow_live_provider_calls: bool = False
    rag_embedding_provider: EmbeddingProvider | None = None
    allow_test_embeddings: bool = False
    rag_database_url: str | None = None
    rag_coordinator_url: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "scenario_directory",
            "runs_directory",
            "recordings_directory",
            "artifacts_directory",
        ):
            if not isinstance(getattr(self, name), Path):
                raise ValueError(f"{name} must be a trusted pathlib Path")
        if (
            not isinstance(self.allowed_origins, tuple)
            or len(self.allowed_origins) > 16
        ):
            raise ValueError("allowed_origins must be a tuple of at most 16 values")
        for origin in self.allowed_origins:
            _validate_local_origin(origin)
        if len(set(self.allowed_origins)) != len(self.allowed_origins):
            raise ValueError("allowed_origins must be unique")
        if self.providers is not None:
            if (
                not isinstance(self.providers, tuple)
                or len(self.providers) > MAX_CUSTOM_PROVIDER_BINDINGS
            ):
                raise ValueError(
                    "providers must be a tuple of at most "
                    f"{MAX_CUSTOM_PROVIDER_BINDINGS} values"
                )
            if any(
                not isinstance(item, StudioProviderBinding) for item in self.providers
            ):
                raise ValueError("providers must use StudioProviderBinding values")
            if len({item.provider_id for item in self.providers}) != len(
                self.providers
            ):
                raise ValueError("provider IDs must be unique")
        if type(self.request_body_limit_bytes) is not int or not (
            1 <= self.request_body_limit_bytes <= 1024 * 1024
        ):
            raise ValueError("request body limit must be between 1 byte and 1 MiB")
        if type(self.max_concurrent_operations) is not int or not (
            1 <= self.max_concurrent_operations <= 8
        ):
            raise ValueError("operation concurrency must be from 1 through 8")
        if (
            isinstance(self.operation_timeout_seconds, bool)
            or not isinstance(self.operation_timeout_seconds, (int, float))
            or not 0.1 <= self.operation_timeout_seconds <= 300
        ):
            raise ValueError("operation timeout must be from 0.1 through 300 seconds")
        if type(self.allow_live_provider_calls) is not bool:
            raise ValueError("allow_live_provider_calls must be a boolean")
        if type(self.allow_test_embeddings) is not bool:
            raise ValueError("allow_test_embeddings must be a boolean")
        if self.rag_database_url is not None and (
            not isinstance(self.rag_database_url, str)
            or not self.rag_database_url.strip()
            or len(self.rag_database_url) > 4096
        ):
            raise ValueError("rag_database_url must be a bounded trusted URL or None")
        if self.rag_coordinator_url is not None:
            if not isinstance(self.rag_coordinator_url, str):
                raise ValueError("rag_coordinator_url must be a loopback URL")
            validate_loopback_coordinator_url(self.rag_coordinator_url)
        if self.rag_embedding_provider is not None and any(
            not callable(getattr(self.rag_embedding_provider, name, None))
            for name in ("embed_query", "embed_documents")
        ):
            raise ValueError(
                "rag_embedding_provider must implement the embedding protocol"
            )


def validate_loopback_host(host: str) -> str:
    """Accept loopback IP literals only; DNS names are intentionally rejected."""
    try:
        address = ipaddress.ip_address(host)
    except (TypeError, ValueError):
        raise ValueError("host must be a loopback IP literal") from None
    if not address.is_loopback:
        raise ValueError("host must be a loopback IP literal")
    return str(address)


def _validate_local_origin(origin: str) -> None:
    try:
        parsed = urlsplit(origin)
        host = parsed.hostname
        port = parsed.port
        if (
            parsed.scheme != "http"
            or host is None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if host == "localhost":
            pass
        elif not ipaddress.ip_address(host).is_loopback:
            raise ValueError
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(
            "allowed origins must be explicit local HTTP origins"
        ) from None
