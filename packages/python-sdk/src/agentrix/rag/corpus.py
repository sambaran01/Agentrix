"""Bounded corpus inputs, reproducible manifests, and chunk provenance."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentrix.integrations.vectordb.base import embedding_profile
from agentrix.managed.models import (
    MAX_MANAGED_PAYLOAD_BYTES,
    RetrievalDocument,
    to_json_object,
)
from agentrix.rag.chunking import ChunkingConfig, TextChunk, chunk_text
from agentrix.rag.embeddings import (
    EmbeddingProfile,
    EmbeddingProvider,
    validate_embedding_inputs,
)
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonObject

MAX_CORPUS_DOCUMENTS = 128
MAX_CORPUS_CHUNKS = 128
MAX_CORPUS_MANIFEST_BYTES = 1 * 1024 * 1024
_SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"
_HEX_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class CorpusModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SourceDocument(CorpusModel):
    """Explicit source text supplied for one corpus build."""

    source_id: str = Field(min_length=1, max_length=256)
    version: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1, max_length=MAX_MANAGED_PAYLOAD_BYTES)
    metadata: JsonObject = Field(default_factory=dict)

    @field_validator("source_id", "version")
    @classmethod
    def identity_must_not_be_blank(cls, value: str) -> str:
        if not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError("source identity and version must be non-blank text")
        return value

    @field_validator("content")
    @classmethod
    def source_text_must_be_bounded_utf8(cls, value: str) -> str:
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("source text must contain valid Unicode") from None
        if size > MAX_MANAGED_PAYLOAD_BYTES or not value.strip():
            raise ValueError("source text must be non-empty and within the size limit")
        return value

    @field_validator("metadata", mode="before")
    @classmethod
    def metadata_must_be_strict_json(cls, value: object) -> JsonObject:
        validated = to_json_object(value)
        canonicalize_json_value(validated, max_bytes=MAX_MANAGED_PAYLOAD_BYTES)
        return validated


class ManifestChunk(CorpusModel):
    chunk_id: str = Field(pattern=r"^chunk_[0-9a-f]{64}$")
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    content_sha256: str = Field(pattern=_HEX_SHA256_PATTERN)

    @model_validator(mode="after")
    def span_must_be_non_empty(self) -> ManifestChunk:
        if self.end_char <= self.start_char:
            raise ValueError("chunk span must be non-empty")
        return self


class ManifestSource(CorpusModel):
    source_id: str = Field(min_length=1, max_length=256)
    version: str = Field(min_length=1, max_length=256)
    source_sha256: str = Field(pattern=_HEX_SHA256_PATTERN)
    metadata_sha256: str = Field(pattern=_HEX_SHA256_PATTERN)
    chunks: tuple[ManifestChunk, ...] = Field(
        min_length=1, max_length=MAX_CORPUS_CHUNKS
    )


class CorpusManifest(CorpusModel):
    """Versioned, value-free provenance for a reproducible corpus build."""

    schema_version: Literal[1] = 1
    corpus_id: str = Field(pattern=_SHA256_PATTERN)
    corpus_version: str = Field(min_length=1, max_length=256)
    chunking: ChunkingConfig
    embedding: EmbeddingProfile
    sources: tuple[ManifestSource, ...] = Field(
        min_length=1, max_length=MAX_CORPUS_DOCUMENTS
    )

    @model_validator(mode="after")
    def identities_and_digest_must_match(self) -> CorpusManifest:
        serialized_size = len(self.model_dump_json().encode("utf-8"))
        if serialized_size > MAX_CORPUS_MANIFEST_BYTES:
            raise ValueError("corpus manifest exceeds the 1 MiB size limit")
        chunk_count = sum(len(source.chunks) for source in self.sources)
        if chunk_count > MAX_CORPUS_CHUNKS:
            raise ValueError("corpus manifest exceeds the 128-chunk index limit")
        source_ids = [source.source_id for source in self.sources]
        chunk_ids = [
            chunk.chunk_id for source in self.sources for chunk in source.chunks
        ]
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("corpus source identifiers must be unique")
        if len(chunk_ids) != len(set(chunk_ids)):
            raise ValueError("corpus chunk identifiers must be unique")
        payload = self.model_dump(mode="json", exclude={"corpus_id"})
        if _manifest_id(payload) != self.corpus_id:
            raise ValueError("corpus manifest digest does not match its contents")
        return self


@dataclass(frozen=True, slots=True)
class CorpusChunk:
    chunk_id: str
    source_id: str
    document_version: str
    corpus_version: str
    start_char: int
    end_char: int
    content: str
    content_sha256: str
    source_sha256: str
    metadata: JsonObject

    def to_retrieval_document(self) -> RetrievalDocument:
        metadata: JsonObject = {
            "agentrix_source_id": self.source_id,
            "agentrix_source_version": self.document_version,
            "agentrix_corpus_version": self.corpus_version,
            "agentrix_start_char": self.start_char,
            "agentrix_end_char": self.end_char,
            "agentrix_content_sha256": self.content_sha256,
            "agentrix_source_sha256": self.source_sha256,
            "source_metadata": copy.deepcopy(self.metadata),
        }
        return RetrievalDocument(
            document_id=self.chunk_id,
            content=self.content,
            metadata=metadata,
            version=self.document_version,
        )


@dataclass(frozen=True, slots=True)
class CorpusBuild:
    manifest: CorpusManifest
    chunks: tuple[CorpusChunk, ...]

    def __post_init__(self) -> None:
        sources = {source.source_id: source for source in self.manifest.sources}
        declared_chunks = {
            chunk.chunk_id: (source, chunk)
            for source in self.manifest.sources
            for chunk in source.chunks
        }
        actual_ids = [chunk.chunk_id for chunk in self.chunks]
        if set(declared_chunks) != set(actual_ids) or len(set(actual_ids)) != len(
            self.chunks
        ):
            raise ValueError("corpus chunks do not match their manifest")
        for chunk in self.chunks:
            source = sources.get(chunk.source_id)
            declared_source, declared_chunk = declared_chunks[chunk.chunk_id]
            metadata_hash = _metadata_digest(chunk.metadata)
            if (
                source is None
                or source != declared_source
                or source.version != chunk.document_version
                or self.manifest.corpus_version != chunk.corpus_version
                or source.source_sha256 != chunk.source_sha256
                or source.metadata_sha256 != metadata_hash
                or declared_chunk.start_char != chunk.start_char
                or declared_chunk.end_char != chunk.end_char
                or declared_chunk.content_sha256 != chunk.content_sha256
                or hashlib.sha256(chunk.content.encode("utf-8")).hexdigest()
                != chunk.content_sha256
            ):
                raise ValueError("corpus chunk content or provenance does not match")

    @property
    def retrieval_documents(self) -> tuple[RetrievalDocument, ...]:
        return tuple(chunk.to_retrieval_document() for chunk in self.chunks)


def build_corpus(
    documents: Sequence[SourceDocument],
    *,
    embedding_provider: EmbeddingProvider,
    corpus_version: str,
    chunking: ChunkingConfig | None = None,
) -> CorpusBuild:
    """Build deterministic chunk values and a manifest without calling embeddings."""
    if not isinstance(documents, (list, tuple)) or not documents:
        raise ValueError("corpus documents must be a non-empty bounded sequence")
    if len(documents) > MAX_CORPUS_DOCUMENTS:
        raise ValueError("corpus document count exceeds the 128-document limit")
    if any(not isinstance(document, SourceDocument) for document in documents):
        raise ValueError("corpus documents must use SourceDocument values")
    if not isinstance(corpus_version, str) or not corpus_version.strip():
        raise ValueError("corpus_version must be non-empty")
    if len(corpus_version) > 256:
        raise ValueError("corpus_version exceeds the 256-character limit")
    active_chunking = chunking or ChunkingConfig()
    if not isinstance(active_chunking, ChunkingConfig):
        raise ValueError("chunking must be a ChunkingConfig")
    if len({item.source_id for item in documents}) != len(documents):
        raise ValueError("corpus source identifiers must be unique")

    profile = embedding_profile(embedding_provider)
    ordered_documents = sorted(documents, key=lambda item: item.source_id)
    all_chunks: list[CorpusChunk] = []
    manifest_sources: list[ManifestSource] = []
    for document in ordered_documents:
        source_bytes = document.content.encode("utf-8")
        source_digest = hashlib.sha256(source_bytes).hexdigest()
        text_chunks: tuple[TextChunk, ...] = chunk_text(
            document.content,
            source_id=document.source_id,
            document_version=document.version,
            config=active_chunking,
        )
        if len(all_chunks) + len(text_chunks) > MAX_CORPUS_CHUNKS:
            raise ValueError("corpus chunk count exceeds the 128-chunk index limit")
        refs: list[ManifestChunk] = []
        for text_chunk in text_chunks:
            content_digest = hashlib.sha256(
                text_chunk.content.encode("utf-8")
            ).hexdigest()
            refs.append(
                ManifestChunk(
                    chunk_id=text_chunk.chunk_id,
                    start_char=text_chunk.start_char,
                    end_char=text_chunk.end_char,
                    content_sha256=content_digest,
                )
            )
            all_chunks.append(
                CorpusChunk(
                    chunk_id=text_chunk.chunk_id,
                    source_id=document.source_id,
                    document_version=document.version,
                    corpus_version=corpus_version,
                    start_char=text_chunk.start_char,
                    end_char=text_chunk.end_char,
                    content=text_chunk.content,
                    content_sha256=content_digest,
                    source_sha256=source_digest,
                    metadata=cast(JsonObject, copy.deepcopy(document.metadata)),
                )
            )
        manifest_sources.append(
            ManifestSource(
                source_id=document.source_id,
                version=document.version,
                source_sha256=source_digest,
                metadata_sha256=_metadata_digest(document.metadata),
                chunks=tuple(refs),
            )
        )

    # Enforce the same bounded provider batch contract before an index can be created.
    validate_embedding_inputs(tuple(chunk.content for chunk in all_chunks))
    manifest_payload: dict[str, object] = {
        "schema_version": 1,
        "corpus_version": corpus_version,
        "chunking": active_chunking.model_dump(mode="json"),
        "embedding": profile.model_dump(mode="json"),
        "sources": [item.model_dump(mode="json") for item in manifest_sources],
    }
    manifest = CorpusManifest(
        schema_version=1,
        corpus_id=_manifest_id(manifest_payload),
        corpus_version=corpus_version,
        chunking=active_chunking,
        embedding=profile,
        sources=tuple(manifest_sources),
    )
    serialized_size = len(manifest.model_dump_json().encode("utf-8"))
    if serialized_size > MAX_CORPUS_MANIFEST_BYTES:
        raise ValueError("corpus manifest exceeds the 1 MiB size limit")
    return CorpusBuild(manifest=manifest, chunks=tuple(all_chunks))


def _manifest_id(payload: object) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _metadata_digest(metadata: JsonObject) -> str:
    encoded = json.dumps(
        metadata,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
