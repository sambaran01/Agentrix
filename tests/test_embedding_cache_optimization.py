from __future__ import annotations

import pytest

from agentrix.rag.embeddings import (
    MAX_EMBEDDING_TEXT_BYTES,
    DeterministicFakeEmbeddings,
    EmbeddingContractError,
)


def test_repeated_text_reuses_immutable_cached_vector() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    original = provider._embed_uncached
    calls = 0

    def count_computations(text: str) -> tuple[float, ...]:
        nonlocal calls
        calls += 1
        return original(text)

    provider._embed_uncached = count_computations  # type: ignore[method-assign]
    first = provider.embed_query("same document")
    second = provider.embed_query("same document")

    assert calls == 1
    assert first == second
    assert first is second
    assert isinstance(first, tuple)
    with pytest.raises(TypeError):
        first[0] = 1.0  # type: ignore[index]


def test_cache_is_instance_and_profile_isolated() -> None:
    small = DeterministicFakeEmbeddings(dimension=4, model_id="model-a")
    other_model = DeterministicFakeEmbeddings(dimension=4, model_id="model-b")
    other_dimension = DeterministicFakeEmbeddings(dimension=5, model_id="model-a")

    first = small.embed_query("shared input")
    assert other_model.embed_query("shared input") != first
    assert len(other_dimension.embed_query("shared input")) == 5
    assert len(small._embedding_cache) == 1
    assert len(other_model._embedding_cache) == 1
    assert len(other_dimension._embedding_cache) == 1


def test_cache_capacity_is_bounded_and_large_vectors_are_not_cached() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    capacity = provider._cache_capacity
    for index in range(capacity + 1):
        provider.embed_query(f"document {index}")

    assert capacity > 0
    assert len(provider._embedding_cache) == capacity
    assert all(
        isinstance(key, bytes) and len(key) == 32 for key in provider._embedding_cache
    )
    assert "document" not in repr(tuple(provider._embedding_cache))

    large = DeterministicFakeEmbeddings(dimension=8192)
    assert large._cache_capacity == 0
    large.embed_query("large dimension")
    assert large._embedding_cache == {}


def test_cache_hit_still_validates_input_size() -> None:
    provider = DeterministicFakeEmbeddings(dimension=4)
    provider.embed_query("valid")

    with pytest.raises(EmbeddingContractError, match="size limit"):
        provider.embed_query("x" * (MAX_EMBEDDING_TEXT_BYTES + 1))
