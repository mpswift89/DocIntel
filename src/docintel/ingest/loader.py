"""Open an uploaded file as a PDF, whatever it was (PDF, PNG, JPEG, TIFF).

Images are wrapped into a one-page PDF so the rest of the pipeline has one code
path; such a page has no text layer, so the router sends it to OCR.

PyMuPDF is not thread-safe across documents, so every call into it happens while
holding ``PDF_LOCK``. OCR and OpenCV work happen outside the lock.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass

import pymupdf

from docintel.config import Settings
from docintel.errors import (
    CorruptDocumentError,
    DocumentTooLargeError,
    EncryptedDocumentError,
    UnsupportedDocumentError,
)

PDF_LOCK = threading.RLock()

_IMAGE_MAGIC: list[tuple[bytes, str]] = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
]


def sniff_type(data: bytes) -> str:
    """Identify the file by its magic bytes (never by the client's filename or MIME)."""
    head = data[:1024]
    if b"%PDF-" in head:
        return "pdf"
    for magic, kind in _IMAGE_MAGIC:
        if data.startswith(magic):
            return kind
    raise UnsupportedDocumentError(
        "Unsupported file type. Send a PDF, PNG, JPEG or TIFF.",
        hint="The type is detected from the file contents, not its name.",
    )


@dataclass
class LoadedDocument:
    pdf: pymupdf.Document
    source_type: str  # pdf | png | jpeg | tiff
    sha256: str
    page_count: int

    def close(self) -> None:
        with PDF_LOCK:
            self.pdf.close()


def load_document(data: bytes, settings: Settings) -> LoadedDocument:
    if not data:
        raise UnsupportedDocumentError("The uploaded file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise DocumentTooLargeError(f"File exceeds {settings.max_upload_mb} MB.")
    kind = sniff_type(data)
    digest = hashlib.sha256(data).hexdigest()
    with PDF_LOCK:
        try:
            if kind == "pdf":
                pdf = pymupdf.open(stream=data, filetype="pdf")
            else:
                img = pymupdf.open(stream=data, filetype=kind)
                pdf = pymupdf.open("pdf", img.convert_to_pdf())
                img.close()
        except Exception as exc:  # PyMuPDF raises several types for broken files
            raise CorruptDocumentError(f"Could not open the {kind.upper()} file: {exc}") from exc
        if pdf.needs_pass:
            pdf.close()
            raise EncryptedDocumentError("The PDF is password-protected.")
        count = pdf.page_count
    if count == 0:
        raise CorruptDocumentError("The document has no pages.")
    if count > settings.max_pages:
        with PDF_LOCK:
            pdf.close()
        raise DocumentTooLargeError(
            f"The document has {count} pages; the limit is {settings.max_pages}.",
            hint="Raise DOCINTEL_MAX_PAGES or split the document.",
        )
    return LoadedDocument(pdf=pdf, source_type=kind, sha256=digest, page_count=count)
