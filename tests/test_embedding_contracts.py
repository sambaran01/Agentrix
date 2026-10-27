from __future__ import annotations

import importlib

import pytest

from agentrix.rag.embeddings import (
    MAX_EMBEDDING_BATCH_BYTES,
    DeterministicFakeEmbeddings,
    EmbeddingContractError,
    configured_embedding_provider,
    validate_embedding,
    validate_embedding_inputs,
)


def test_real_provider_construction_does_not_import_optional_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = importlib.import_module

    def forbidden(name: str, package: str | None = None):
        if name in {"openai", "httpx", "chromadb", "qdrant_client"}:
            pytest.fail("constructor must not import optional transports")
        return original(name, package)

    monkeypatch.setattr(importlib, "import_module", forbidden)
    for choice in ("openai", "ollama"):
        provider = configured_embedding_provider(
            {
                "AGENTRIX_EMBEDDING_PROVIDER": choice,
                "AGENTRIX_EMBEDDING_MODEL": "explicit-model",
                "AGENTRIX_EMBEDDING_DIMENSION": "2",
            }
        )
        assert provider.dimension == 2
        assert provider.model_id == "explicit-model"


def test_total_batch_bytes_are_bounded() -> None:
    with pytest.raises(EmbeddingContractError, match="batch"):
        validate_embedding_inputs(["a" * (MAX_EMBEDDING_BATCH_BYTES // 8)] * 9)


def test_very_large_integer_is_not_a_finite_float() -> None:
    with pytest.raises(EmbeddingContractError, match="finite"):
        validate_embedding([10**400], dimension=1)


def test_hash_vectors_remain_deterministic_nonsemantic_fixtures() -> None:
    provider = DeterministicFakeEmbeddings(dimension=4)
    assert provider.embed_query("one two") == provider.embed_documents(["one two"])[0]
    assert provider.profile.provider == "deterministic"
    assert provider.embed_query("") == (0, 0, 0, 0)


def test_profiles_preserve_existing_fixture_model_id_strings() -> None:
    provider = DeterministicFakeEmbeddings(model_id="my fixture model")
    assert provider.profile.model_id == "my fixture model"


@pytest.mark.parametrize("choice", [None, "unknown", ""])
def test_no_real_provider_is_selected_implicitly(choice: str | None) -> None:
    config = {"OPENAI_API_KEY": "not-a-real-key"}
    if choice is not None:
        config["AGENTRIX_EMBEDDING_PROVIDER"] = choice
    with pytest.raises(EmbeddingContractError):
        configured_embedding_provider(config)


@pytest.mark.parametrize("choice", ["openai", "ollama"])
def test_missing_optional_transport_is_actionable_and_lazy(
    choice: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = importlib.import_module

    def missing(name: str, package: str | None = None):
        if name in {"openai", "httpx"}:
            raise ImportError("private environment detail")
        return original(name, package)

    provider = configured_embedding_provider(
        {
            "AGENTRIX_EMBEDDING_PROVIDER": choice,
            "AGENTRIX_EMBEDDING_MODEL": "explicit-model",
            "AGENTRIX_EMBEDDING_DIMENSION": "2",
        }
    )
    monkeypatch.setattr(importlib, "import_module", missing)
    with pytest.raises(ImportError, match=rf"agentrix\[{choice}\]") as caught:
        provider.embed_query("one")
    assert "private" not in str(caught.value)
