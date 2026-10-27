"""Deterministic Unicode-safe text chunking with source character spans."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_CHUNK_SIZE_CHARS = 16_384
MAX_CHUNK_SOURCE_BYTES = 1 * 1024 * 1024


class ChunkingConfig(BaseModel):
    """Character-based chunking settings; spans use Python Unicode code points."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    chunk_size_chars: int = Field(default=1200, ge=1, le=MAX_CHUNK_SIZE_CHARS)
    overlap_chars: int = Field(default=120, ge=0, le=MAX_CHUNK_SIZE_CHARS - 1)

    @model_validator(mode="after")
    def overlap_must_be_smaller_than_chunk(self) -> ChunkingConfig:
        if self.overlap_chars >= self.chunk_size_chars:
            raise ValueError("overlap_chars must be smaller than chunk_size_chars")
        return self


@dataclass(frozen=True, slots=True)
class TextChunk:
    chunk_id: str
    start_char: int
    end_char: int
    content: str


def chunk_text(
    text: str,
    *,
    source_id: str,
    document_version: str,
    config: ChunkingConfig | None = None,
) -> tuple[TextChunk, ...]:
    """Split text into bounded, overlapping slices without Unicode normalization."""
    active_config = ChunkingConfig() if config is None else config
    if not isinstance(active_config, ChunkingConfig):
        raise ValueError("config must be a ChunkingConfig")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("chunking requires non-empty text")
    try:
        text_size = len(text.encode("utf-8"))
        source_id_size = len(source_id.encode("utf-8"))
        version_size = len(document_version.encode("utf-8"))
    except (AttributeError, UnicodeEncodeError):
        raise ValueError("chunking inputs must be valid Unicode text") from None
    if text_size > MAX_CHUNK_SOURCE_BYTES:
        raise ValueError("source text exceeds the 1 MiB chunking limit")
    if (
        not isinstance(source_id, str)
        or not source_id.strip()
        or source_id_size > 256
        or any(ord(character) < 32 for character in source_id)
    ):
        raise ValueError("source_id must be non-empty bounded text")
    if (
        not isinstance(document_version, str)
        or not document_version.strip()
        or version_size > 256
        or any(ord(character) < 32 for character in document_version)
    ):
        raise ValueError("document_version must be non-empty bounded text")

    size = active_config.chunk_size_chars
    step = size - active_config.overlap_chars
    chunks: list[TextChunk] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        content = text[start:end]
        if content.strip():
            identity = json.dumps(
                [source_id, document_version, start, end, content],
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("ascii")
            chunk_id = (
                "chunk_"
                + hashlib.sha256(b"agentrix-rag-chunk-v1\0" + identity).hexdigest()
            )
            chunks.append(
                TextChunk(
                    chunk_id=chunk_id,
                    start_char=start,
                    end_char=end,
                    content=content,
                )
            )
        if end == len(text):
            break
        start += step

    if not chunks:
        raise ValueError("chunking requires non-empty text")
    return tuple(chunks)
