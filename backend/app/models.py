from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return str(uuid.uuid4())


class JobStatus(str, enum.Enum):
    created = "created"
    uploaded = "uploaded"
    # Reserved for later phases — not used yet
    extracting = "extracting"
    review = "review"
    queued = "queued"
    automating = "automating"
    needs_action = "needs_action"
    quoted = "quoted"
    failed = "failed"


class DocumentCategory(str, enum.Enum):
    emirates_id = "emirates_id"
    driving_licence = "driving_licence"
    mulkiya = "mulkiya"
    # Legacy side-specific values kept for existing records / routing.
    mulkiya_front = "mulkiya_front"
    mulkiya_back = "mulkiya_back"
    # Vehicle Clearance Certificate (customs) — Buy Insurance → VCC workflow only.
    vcc = "vcc"
    other = "other"


class InsuranceType(str, enum.Enum):
    """Top-level workflow chosen before document upload."""

    renewal = "renewal"  # Renew My Own Vehicle Insurance (existing workflow)
    buy_vcc = "buy_vcc"  # Buy Insurance for a New or Used Car → VCC


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus), default=JobStatus.created, nullable=False
    )
    # Existing rows are Renewal jobs (added via init_db ALTER with DEFAULT 'renewal').
    insurance_type: Mapped[InsuranceType] = mapped_column(
        Enum(InsuranceType, native_enum=False, create_constraint=False, length=32),
        default=InsuranceType.renewal,
        nullable=False,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    documents: Mapped[list[Document]] = relationship(
        "Document",
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="Document.created_at",
    )
    extraction: Mapped[JobExtraction | None] = relationship(
        "JobExtraction",
        back_populates="job",
        cascade="all, delete-orphan",
        uselist=False,
    )
    review: Mapped[JobReview | None] = relationship(
        "JobReview",
        back_populates="job",
        cascade="all, delete-orphan",
        uselist=False,
    )


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[DocumentCategory] = mapped_column(
        Enum(DocumentCategory, native_enum=False, create_constraint=False),
        nullable=False,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # Path relative to DATA_DIR for portable persistence across hosts
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # SHA-256 of file bytes for incremental extraction cache keys
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    job: Mapped[Job] = relationship("Job", back_populates="documents")
    extraction_cache: Mapped[DocumentExtraction | None] = relationship(
        "DocumentExtraction",
        back_populates="document",
        cascade="all, delete-orphan",
        uselist=False,
    )


class JobExtraction(Base):
    """Persisted structured extraction result for a job (Phase 2)."""

    __tablename__ = "job_extractions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    job_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True when documents changed after the last successful extraction
    needs_refresh: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    job: Mapped[Job] = relationship("Job", back_populates="extraction")


class DocumentExtractionStatus(str, enum.Enum):
    success = "success"
    failed = "failed"


class DocumentExtraction(Base):
    """Per-document OpenAI extraction cache (incremental extraction)."""

    __tablename__ = "document_extractions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[DocumentExtractionStatus] = mapped_column(
        Enum(DocumentExtractionStatus),
        default=DocumentExtractionStatus.success,
        nullable=False,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    document: Mapped[Document] = relationship(
        "Document", back_populates="extraction_cache"
    )


class ReviewStatus(str, enum.Enum):
    draft = "draft"
    confirmed = "confirmed"


class JobReview(Base):
    """Editable reviewed case data (Phase 3)."""

    __tablename__ = "job_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    job_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    status: Mapped[ReviewStatus] = mapped_column(
        Enum(ReviewStatus), default=ReviewStatus.draft, nullable=False
    )
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    conflicts_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    source_extraction_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    job: Mapped[Job] = relationship("Job", back_populates="review")
