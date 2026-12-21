"""Typed errors. Each carries a stable ``code`` and the HTTP status the API maps it to."""

from __future__ import annotations


class DocIntelError(Exception):
    code = "docintel_error"
    http_status = 500

    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict:
        body = {"code": self.code, "message": self.message}
        if self.hint:
            body["hint"] = self.hint
        return body


class UnsupportedDocumentError(DocIntelError):
    code = "unsupported_document"
    http_status = 415


class DocumentTooLargeError(DocIntelError):
    code = "document_too_large"
    http_status = 413


class EncryptedDocumentError(DocIntelError):
    code = "encrypted_document"
    http_status = 422


class CorruptDocumentError(DocIntelError):
    code = "corrupt_document"
    http_status = 422


class OCRUnavailableError(DocIntelError):
    code = "ocr_unavailable"
    http_status = 503


class LLMError(DocIntelError):
    code = "llm_error"
    http_status = 502


class LLMUnavailableError(LLMError):
    code = "llm_unavailable"
    http_status = 503


class LLMOutputError(LLMError):
    """The model answered, but not with output that matches the extraction schema."""

    code = "llm_invalid_output"


class LLMRefusalError(LLMError):
    code = "llm_refusal"
