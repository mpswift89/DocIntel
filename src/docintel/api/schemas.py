"""Request/response models of the HTTP API (the extraction result itself is models.ExtractionResult)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from docintel.fields import FIELD_NAMES
from docintel.models import ExtractionResult


class JobAccepted(BaseModel):
    job_id: str
    state: str
    status_url: str


class JobSummary(BaseModel):
    job_id: str
    filename: str
    state: Literal["queued", "processing", "done", "failed"]
    decision: str | None = None
    confidence: float | None = None
    reviewed: bool = False
    created_at: str
    updated_at: str


class JobView(JobSummary):
    error: dict | None = None
    result: ExtractionResult | None = None
    review: dict | None = None


class ReviewRequest(BaseModel):
    action: Literal["approve", "reject"]
    reviewer: str = Field(default="", max_length=200, description="ignored when the caller signed in")
    corrections: dict[str, str] = Field(default_factory=dict, description="field -> corrected normalized value")
    note: str = Field(default="", max_length=2000)

    @field_validator("corrections")
    @classmethod
    def _known_fields(cls, v: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(v) - set(FIELD_NAMES))
        if unknown:
            raise ValueError(f"unknown field(s): {', '.join(unknown)}")
        return v


def summary(job: dict) -> dict:
    return {
        "job_id": job["id"],
        "filename": job["filename"],
        "state": job["state"],
        "decision": job.get("decision"),
        "confidence": job.get("confidence"),
        "reviewed": job.get("review") is not None,
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
    }
