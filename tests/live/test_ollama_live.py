"""Opt-in smoke acceptance for models already installed in local Ollama.

These tests only call ``/api/tags``, ``/api/chat``, and ``/api/embed``. They
never pull, create, or modify an Ollama model. Guard tests run offline.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping

import pytest


def _blocked_reason(environment: Mapping[str, str]) -> str | None:
    if environment.get("AGENTRIX_RUN_LIVE_OLLAMA") != "1":
        return "BLOCKED: explicit AGENTRIX_RUN_LIVE_OLLAMA=1 opt-in is required."
    if not environment.get("AGENTRIX_OLLAMA_MODEL", "").strip():
        return "BLOCKED: AGENTRIX_OLLAMA_MODEL must name an already installed model."
    if not environment.get("AGENTRIX_OLLAMA_EMBEDDING_MODEL", "").strip():
        return (
            "BLOCKED: AGENTRIX_OLLAMA_EMBEDDING_MODEL must name an already "
            "installed embedding model."
        )
    dimension = environment.get("AGENTRIX_OLLAMA_EMBEDDING_DIMENSION", "")
    if not dimension.isdecimal() or int(dimension) <= 0:
        return (
            "BLOCKED: AGENTRIX_OLLAMA_EMBEDDING_DIMENSION must be a positive integer."
        )
    return None


@pytest.mark.parametrize(
    "environment,expected",
    [
        ({}, "opt-in"),
        ({"AGENTRIX_RUN_LIVE_OLLAMA": "true"}, "opt-in"),
        ({"AGENTRIX_RUN_LIVE_OLLAMA": "1"}, "AGENTRIX_OLLAMA_MODEL"),
        (
            {"AGENTRIX_RUN_LIVE_OLLAMA": "1", "AGENTRIX_OLLAMA_MODEL": "chat"},
            "EMBEDDING_MODEL",
        ),
        (
            {
                "AGENTRIX_RUN_LIVE_OLLAMA": "1",
                "AGENTRIX_OLLAMA_MODEL": "chat",
                "AGENTRIX_OLLAMA_EMBEDDING_MODEL": "embed",
            },
            "DIMENSION",
        ),
    ],
)
def test_ollama_live_guard_fails_closed(
    environment: dict[str, str], expected: str
) -> None:
    reason = _blocked_reason(environment)
    assert reason is not None and reason.startswith("BLOCKED:")
    assert expected in reason


@pytest.mark.live
def test_ollama_live_chat_and_embedding_use_existing_models_only(
    record_property: Callable[[str, object], None],
) -> None:
    """Check installed models, then make one chat and one embedding request."""
    reason = _blocked_reason(os.environ)
    if reason is not None:
        record_property("evidence", "BLOCKED")
        pytest.skip(reason)

    from agentrix.integrations.ollama_embeddings import OllamaEmbeddings
    from agentrix.managed.models import ModelMessage, ModelRequest
    from agentrix.managed.ollama import OllamaProvider

    endpoint = os.environ.get("AGENTRIX_OLLAMA_ENDPOINT", "http://127.0.0.1:11434")
    chat_model = os.environ["AGENTRIX_OLLAMA_MODEL"]
    embedding_model = os.environ["AGENTRIX_OLLAMA_EMBEDDING_MODEL"]
    dimension = int(os.environ["AGENTRIX_OLLAMA_EMBEDDING_DIMENSION"])

    async def run_chat() -> str:
        provider = OllamaProvider(
            endpoint=endpoint, model=chat_model, timeout_seconds=30
        )
        installed = await provider.health_check()
        if chat_model not in installed or embedding_model not in installed:
            pytest.skip(
                "BLOCKED: configured chat or embedding model is not installed; "
                "harness never pulls models."
            )
        response = await provider.generate(
            ModelRequest(
                model=chat_model,
                messages=(ModelMessage(role="user", content="Reply with OK."),),
            )
        )
        assert response.content.strip()
        assert response.provider_model_id == chat_model
        if response.usage is not None:
            assert response.usage.input_tokens >= 0
            assert response.usage.output_tokens >= 0
        return response.content

    async def run() -> str:
        return await run_chat()

    response_text = asyncio.run(run())
    embeddings = OllamaEmbeddings(
        model_id=embedding_model,
        dimension=dimension,
        timeout=30,
        endpoint=endpoint,
    )
    try:
        # The Ollama embed endpoint returns the actual installed model name. A
        # missing model returns 404; it is never pulled by this harness.
        vectors = embeddings.embed_documents(
            ("Agentrix local acceptance.", "Vector check.")
        )
        assert len(vectors) == 2
        assert all(len(vector) == dimension for vector in vectors)
        assert all(
            value == value and abs(value) != float("inf")
            for vector in vectors
            for value in vector
        )
    finally:
        embeddings.close()

    assert response_text
    record_property("evidence", "live-success")
