"""Trusted local development server configuration for the Studio API."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

import uvicorn

from agentrix.rag.embeddings import (
    DeterministicFakeEmbeddings,
    configured_embedding_provider,
)
from agentrix.studio.service import create_app
from agentrix.studio.settings import DEFAULT_ALLOWED_ORIGINS, StudioSettings


def _live_calls_enabled() -> bool:
    value = os.environ.get("AGENTRIX_STUDIO_ALLOW_LIVE_PROVIDER_CALLS", "false")
    if value.casefold() not in {"true", "false"}:
        raise ValueError(
            "AGENTRIX_STUDIO_ALLOW_LIVE_PROVIDER_CALLS must be true or false"
        )
    return value.casefold() == "true"


def build_settings() -> StudioSettings:
    if "AGENTRIX_EMBEDDING_PROVIDER" in os.environ:
        embedding_provider = configured_embedding_provider(os.environ)
        allow_test_embeddings = False
    else:
        # Free local path; the API reports this as deterministic and non-semantic.
        embedding_provider = DeterministicFakeEmbeddings()
        allow_test_embeddings = True

    return StudioSettings(
        scenario_directory=Path("scenarios"),
        runs_directory=Path(".agentrix/runs"),
        recordings_directory=Path(".agentrix/recordings"),
        artifacts_directory=Path(".agentrix/studio"),
        allowed_origins=DEFAULT_ALLOWED_ORIGINS
        + ("http://127.0.0.1:5174", "http://localhost:5174"),
        allow_live_provider_calls=_live_calls_enabled(),
        rag_embedding_provider=embedding_provider,
        allow_test_embeddings=allow_test_embeddings,
        rag_owner_id=_rag_owner_id(),
        rag_database_url=os.environ.get("AGENTRIX_DATABASE_URL"),
    )


def _rag_owner_id() -> UUID | None:
    raw = os.environ.get("AGENTRIX_STUDIO_RAG_OWNER_ID")
    if raw is None:
        return None
    try:
        return UUID(raw)
    except ValueError:
        raise ValueError("AGENTRIX_STUDIO_RAG_OWNER_ID must be a UUID") from None


def main() -> None:
    """Run Studio on loopback; no provider call is made during startup."""
    uvicorn.run(
        create_app(build_settings()),
        host="127.0.0.1",
        port=8766,
        reload=False,
        access_log=False,
        log_level="info",
    )
