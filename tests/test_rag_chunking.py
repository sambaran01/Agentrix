from __future__ import annotations

import pytest

from agentrix.rag.chunking import (
    MAX_CHUNK_SOURCE_BYTES,
    ChunkingConfig,
    chunk_text,
)


def test_chunk_text_preserves_unicode_and_exact_source_spans() -> None:
    chunks = chunk_text(
        "A🙂BC",
        source_id="manual",
        document_version="v1",
        config=ChunkingConfig(chunk_size_chars=2, overlap_chars=1),
    )

    assert [item.content for item in chunks] == ["A🙂", "🙂B", "BC"]
    assert [(item.start_char, item.end_char) for item in chunks] == [
        (0, 2),
        (1, 3),
        (2, 4),
    ]
    assert all(
        item.content == "A🙂BC"[item.start_char : item.end_char] for item in chunks
    )
    assert len({item.chunk_id for item in chunks}) == len(chunks)


def test_chunk_ids_are_stable_for_the_same_source_and_version() -> None:
    first = chunk_text(
        "stable text",
        source_id="policy/refund",
        document_version="2026-01",
        config=ChunkingConfig(chunk_size_chars=5, overlap_chars=1),
    )
    second = chunk_text(
        "stable text",
        source_id="policy/refund",
        document_version="2026-01",
        config=ChunkingConfig(chunk_size_chars=5, overlap_chars=1),
    )

    assert [item.chunk_id for item in first] == [item.chunk_id for item in second]


def test_chunk_identity_rejects_control_characters_in_source_fields() -> None:
    with pytest.raises(ValueError, match="source_id"):
        chunk_text("x", source_id="source\0doc", document_version="v1")
    with pytest.raises(ValueError, match="document_version"):
        chunk_text("x", source_id="source", document_version="doc\0v1")


def test_chunking_rejects_blank_input_and_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        chunk_text("  \n", source_id="doc", document_version="v1")
    with pytest.raises(ValueError):
        ChunkingConfig(chunk_size_chars=0)
    with pytest.raises(ValueError, match="overlap"):
        ChunkingConfig(chunk_size_chars=4, overlap_chars=4)


def test_chunking_rejects_invalid_unicode_and_oversized_sources() -> None:
    with pytest.raises(ValueError, match="Unicode"):
        chunk_text("\ud800", source_id="doc", document_version="v1")
    with pytest.raises(ValueError, match="1 MiB"):
        chunk_text(
            "x" * (MAX_CHUNK_SOURCE_BYTES + 1),
            source_id="doc",
            document_version="v1",
        )
