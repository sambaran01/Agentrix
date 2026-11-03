from __future__ import annotations

import pytest

from agentrix.studio.document_parser import DocumentParseError, parse_rag_document


@pytest.mark.parametrize(
    ("filename", "mime_type", "payload", "expected"),
    [
        ("guide.txt", "text/plain", b"hello\r\nworld", "hello\nworld"),
        ("guide.md", "text/markdown", b"# Heading\ntext", "# Heading\ntext"),
    ],
)
def test_parse_text_documents(
    filename: str, mime_type: str, payload: bytes, expected: str
) -> None:
    parsed = parse_rag_document(filename, mime_type, payload)
    assert parsed.text == expected
    assert parsed.file_size == len(payload)
    assert len(parsed.content_sha256) == 64


@pytest.mark.parametrize(
    ("filename", "mime_type", "payload"),
    [
        ("../secret.txt", "text/plain", b"text"),
        ("notes.txt", "application/pdf", b"text"),
        ("notes.pdf", "application/pdf", b"not a PDF"),
        ("broken.pdf", "application/pdf", b"%PDF-1.4\n%%EOF\n"),
        ("empty.md", "text/markdown", b"  \n"),
        ("binary.txt", "text/plain", b"\xff\x00"),
    ],
)
def test_reject_invalid_upload(filename: str, mime_type: str, payload: bytes) -> None:
    with pytest.raises(DocumentParseError):
        parse_rag_document(filename, mime_type, payload)


def test_reject_oversized_upload() -> None:
    with pytest.raises(DocumentParseError, match="1 MiB"):
        parse_rag_document("large.txt", "text/plain", b"x" * (1024 * 1024 + 1))


def test_parse_text_pdf() -> None:
    payload = _minimal_text_pdf("Persistent RAG PDF fixture")
    parsed = parse_rag_document("guide.pdf", "application/pdf", payload)
    assert "Persistent RAG PDF fixture" in parsed.text
    assert parsed.parser_version == "pypdf-text-v1"


def _minimal_text_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, item in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + item + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    return bytes(pdf)
