from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.extraction_schema import ExtractionOut
from app.insurance_types import (
    missing_document_categories,
    required_document_categories,
)
from app.models import DocumentCategory, InsuranceType, Job, JobStatus
from app.review_schema import ReviewOut
from app.services.review import review_to_out


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in_minutes: int


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class DocumentOut(BaseModel):
    id: str
    job_id: str
    category: DocumentCategory
    original_filename: str
    content_type: str
    size_bytes: int
    created_at: datetime

    model_config = {"from_attributes": True}


class JobCreate(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)
    # Chosen before document upload. Defaults to the existing Renewal workflow so
    # older clients that send no body keep working.
    insurance_type: InsuranceType = InsuranceType.renewal


class ExtractionStatsOut(BaseModel):
    openai_calls: int = 0
    cache_hits: int = 0
    documents_considered: int = 0
    force: bool = False


class JobOut(BaseModel):
    id: str
    status: JobStatus
    insurance_type: InsuranceType = InsuranceType.renewal
    # Informational: upload categories this workflow needs / still lacks.
    required_documents: list[DocumentCategory] = []
    missing_documents: list[DocumentCategory] = []
    notes: str | None
    created_at: datetime
    updated_at: datetime
    documents: list[DocumentOut] = []
    extraction: ExtractionOut | None = None
    extraction_error: str | None = None
    extraction_stale: bool = False
    review: ReviewOut | None = None
    extraction_stats: ExtractionStatsOut | None = None

    model_config = {"from_attributes": True}


class HealthOut(BaseModel):
    status: Literal["ok"]
    app: str
    env: str


def job_to_out(job: Job) -> JobOut:
    extraction = None
    extraction_error = None
    extraction_stale = False
    if job.extraction is not None:
        extraction_error = job.extraction.error_message
        extraction_stale = bool(job.extraction.needs_refresh)
        if job.extraction.payload_json:
            extraction = ExtractionOut.model_validate_json(job.extraction.payload_json)
    review = review_to_out(job.review) if job.review is not None else None
    uploaded = {doc.category for doc in job.documents}
    return JobOut(
        id=job.id,
        status=job.status,
        insurance_type=job.insurance_type,
        required_documents=list(required_document_categories(job.insurance_type)),
        missing_documents=missing_document_categories(job.insurance_type, uploaded),
        notes=job.notes,
        created_at=job.created_at,
        updated_at=job.updated_at,
        documents=[DocumentOut.model_validate(doc) for doc in job.documents],
        extraction=extraction,
        extraction_error=extraction_error,
        extraction_stale=extraction_stale,
        review=review,
    )
