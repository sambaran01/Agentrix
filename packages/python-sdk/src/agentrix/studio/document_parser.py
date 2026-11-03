"""Safe bounded parsing of user-uploaded text, Markdown, and text PDFs."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import PurePath
from typing import Literal

MAX_RAG_UPLOAD_BYTES = 1 * 1024 * 1024
MAX_RAG_EXTRACTED_BYTES = 1 * 1024 * 1024
_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,254}$")

type RagMimeType = Literal["text/plain", "text/markdown", "application/pdf"]


class DocumentParseError(ValueError):
    """Sanitized unsupported, malformed, empty, or oversized upload."""


@dataclass(frozen=True, slots=True)
class ParsedRagDocument:
    filename: str
    mime_type: RagMimeType
    file_size: int
    content_sha256: str
    text: str
    parser_version: str


def parse_rag_document(filename: str, mime_type: str, data: bytes) -> ParsedRagDocument:
    """Validate and parse one bounded upload without writing it to public storage."""
    safe_name = _safe_filename(filename)
    if not isinstance(data, bytes) or not data:
        raise DocumentParseError("uploaded document is empty")
    if len(data) > MAX_RAG_UPLOAD_BYTES:
        raise DocumentParseError("uploaded document exceeds the 1 MiB limit")
    suffix = PurePath(safe_name).suffix.casefold()
    expected: dict[str, RagMimeType] = {
        ".txt": "text/plain",
        ".md": "text/markdown",
        ".markdown": "text/markdown",
        ".pdf": "application/pdf",
    }
    actual = expected.get(suffix)
    if actual is None or mime_type != actual:
        raise DocumentParseError("filename extension and content type do not match")

    if actual == "application/pdf":
        if not data.startswith(b"%PDF-"):
            raise DocumentParseError("uploaded PDF signature is invalid")
        text = _extract_pdf(data)
        parser_version = "pypdf-text-v1"
    else:
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            raise DocumentParseError("text document must be valid UTF-8") from None
        if "\x00" in text:
            raise DocumentParseError("text document contains binary data")
        parser_version = "utf8-text-v1"

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise DocumentParseError("document contains no extractable text")
    if len(text.encode("utf-8")) > MAX_RAG_EXTRACTED_BYTES:
        raise DocumentParseError("extracted document exceeds the 1 MiB limit")
    return ParsedRagDocument(
        filename=safe_name,
        mime_type=actual,
        file_size=len(data),
        content_sha256=hashlib.sha256(data).hexdigest(),
        text=text,
        parser_version=parser_version,
    )


def _safe_filename(value: str) -> str:
    if not isinstance(value, str) or not _FILENAME.fullmatch(value):
        raise DocumentParseError("filename contains unsupported characters")
    if PurePath(value).name != value or value in {".", ".."}:
        raise DocumentParseError("filename is invalid")
    return value


def _extract_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise DocumentParseError(
            "PDF parsing requires the Studio PDF dependency"
        ) from None
    try:
        import io

        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted or len(reader.pages) > 100:
            raise DocumentParseError("PDF is encrypted or exceeds the page limit")
        pages: list[str] = []
        extracted_bytes = 0
        for page in reader.pages:
            page_text = page.extract_text() or ""
            extracted_bytes += len(page_text.encode("utf-8"))
            if extracted_bytes > MAX_RAG_EXTRACTED_BYTES:
                raise DocumentParseError("extracted PDF text exceeds the 1 MiB limit")
            pages.append(page_text)
        return "\n".join(pages)
    except DocumentParseError:
        raise
    except Exception:
        raise DocumentParseError("PDF could not be parsed safely") from None
