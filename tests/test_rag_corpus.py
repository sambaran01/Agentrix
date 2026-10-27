from __future__ import annotations

import hashlib
import json

import pytest

from agentrix.rag.chunking import ChunkingConfig
from agentrix.rag.corpus import (
    MAX_CORPUS_CHUNKS,
    CorpusManifest,
    ManifestChunk,
    ManifestSource,
    SourceDocument,
    build_corpus,
)
from agentrix.rag.embeddings import DeterministicFakeEmbeddings


def test_manifest_is_reproducible_and_contains_hashes_not_document_text() -> None:
    document = SourceDocument(
        source_id="policies/refund",
        version="v1",
        content="Private support policy: refunds within 30 days.",
        metadata={"private_marker": "secret-metadata"},
    )
    provider = DeterministicFakeEmbeddings(dimension=8)

    first = build_corpus(
        [document], embedding_provider=provider, corpus_version="release-1"
    )
    second = build_corpus(
        [document], embedding_provider=provider, corpus_version="release-1"
    )

    assert first.manifest == second.manifest
    serialized = first.manifest.model_dump_json()
    assert document.content not in serialized
    assert "secret-metadata" not in serialized
    assert "private_marker" not in serialized
    assert hashlib.sha256(document.content.encode()).hexdigest() in serialized
    assert first.manifest.embedding == provider.profile
    assert first.chunks[0].content == document.content
    assert first.chunks[0].metadata == document.metadata


def test_manifest_tracks_source_spans_and_chunk_content_digests() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    build = build_corpus(
        [SourceDocument(source_id="guide", version="v2", content="abcdef")],
        embedding_provider=provider,
        corpus_version="corpus-v2",
    )

    manifest_source = build.manifest.sources[0]
    assert manifest_source.source_id == "guide"
    assert manifest_source.version == "v2"
    assert manifest_source.chunks[0].start_char == 0
    assert manifest_source.chunks[0].end_char == 6
    assert (
        manifest_source.chunks[0].content_sha256
        == hashlib.sha256(b"abcdef").hexdigest()
    )
    assert build.manifest.corpus_version == "corpus-v2"


def test_corpus_rejects_duplicate_sources_blank_text_and_excessive_chunking() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    repeated = SourceDocument(source_id="same", version="v1", content="text")
    with pytest.raises(ValueError, match="unique"):
        build_corpus(
            [repeated, repeated],
            embedding_provider=provider,
            corpus_version="v1",
        )

    with pytest.raises(ValueError):
        SourceDocument(source_id="blank", version="v1", content="  ")

    with pytest.raises(ValueError, match="chunk count"):
        build_corpus(
            [SourceDocument(source_id="large", version="v1", content="x" * 129)],
            embedding_provider=provider,
            corpus_version="v1",
            chunking=ChunkingConfig(chunk_size_chars=1, overlap_chars=0),
        )


def test_manifest_validation_rejects_extra_fields() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    build = build_corpus(
        [SourceDocument(source_id="doc", version="v1", content="text")],
        embedding_provider=provider,
        corpus_version="v1",
    )
    payload = build.manifest.model_dump(mode="json")
    payload["secret_text"] = "must not be accepted"
    with pytest.raises(ValueError):
        type(build.manifest).model_validate_json(
            json.dumps(payload, ensure_ascii=False)
        )


def test_manifest_digest_rejects_tampering() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    build = build_corpus(
        [SourceDocument(source_id="doc", version="v1", content="text")],
        embedding_provider=provider,
        corpus_version="v1",
    )
    payload = build.manifest.model_dump(mode="json")
    payload["corpus_version"] = "tampered"
    with pytest.raises(ValueError, match="digest"):
        type(build.manifest).model_validate_json(
            json.dumps(payload, ensure_ascii=False)
        )


def test_direct_manifest_validation_rejects_more_than_128_chunks() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    chunks = tuple(
        ManifestChunk(
            chunk_id=f"chunk_{index:064x}",
            start_char=0,
            end_char=1,
            content_sha256="0" * 64,
        )
        for index in range(MAX_CORPUS_CHUNKS + 1)
    )
    sources = (
        ManifestSource(
            source_id="source-a",
            version="v1",
            source_sha256="0" * 64,
            metadata_sha256="0" * 64,
            chunks=chunks[:65],
        ),
        ManifestSource(
            source_id="source-b",
            version="v1",
            source_sha256="1" * 64,
            metadata_sha256="1" * 64,
            chunks=chunks[65:],
        ),
    )

    with pytest.raises(ValueError, match="128-chunk"):
        CorpusManifest.model_validate(
            {
                "schema_version": 1,
                "corpus_id": "sha256:" + "0" * 64,
                "corpus_version": "v1",
                "chunking": ChunkingConfig(chunk_size_chars=1, overlap_chars=0),
                "embedding": provider.profile,
                "sources": sources,
            }
        )


def test_direct_manifest_validation_rejects_more_than_one_mib() -> None:
    provider = DeterministicFakeEmbeddings(dimension=8)
    sources = tuple(
        ManifestSource(
            source_id=f"source-{source_index}-" + "s" * 230,
            version="v" * 256,
            source_sha256="0" * 64,
            metadata_sha256="1" * 64,
            chunks=tuple(
                ManifestChunk(
                    chunk_id="chunk_"
                    + f"{source_index * MAX_CORPUS_CHUNKS + chunk_index:064x}",
                    start_char=0,
                    end_char=1,
                    content_sha256="2" * 64,
                )
                for chunk_index in range(MAX_CORPUS_CHUNKS)
            ),
        )
        for source_index in range(128)
    )

    with pytest.raises(ValueError, match="1 MiB"):
        CorpusManifest.model_validate(
            {
                "schema_version": 1,
                "corpus_id": "sha256:" + "0" * 64,
                "corpus_version": "v1",
                "chunking": ChunkingConfig(chunk_size_chars=1, overlap_chars=0),
                "embedding": provider.profile,
                "sources": sources,
            }
        )
