from __future__ import annotations

import pytest

from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio.dev_server import build_settings


def test_development_studio_defaults_to_no_provider_calls_and_fake_embeddings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTRIX_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("AGENTRIX_STUDIO_ALLOW_LIVE_PROVIDER_CALLS", raising=False)

    settings = build_settings()

    assert settings.allow_live_provider_calls is False
    assert isinstance(settings.rag_embedding_provider, DeterministicFakeEmbeddings)
    assert settings.allow_test_embeddings is True
    assert "http://127.0.0.1:5174" in settings.allowed_origins


def test_development_studio_requires_explicit_boolean_for_live_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTRIX_STUDIO_ALLOW_LIVE_PROVIDER_CALLS", "enabled")

    with pytest.raises(ValueError, match="must be true or false"):
        build_settings()
