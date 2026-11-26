"""Review draft/confirm persistence and extraction conflict reconciliation."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.extraction_schema import ALL_FIELDS_WITH_VCC, ExtractionOut
from app.models import Job, JobReview, JobStatus, ReviewStatus
from app.review_schema import (
    ReviewConflict,
    ReviewOut,
    ReviewPayload,
    ReviewSaveRequest,
    _norm,
    apply_gender_suggestion,
    apply_name_part_suggestions,
    apply_registration_region_suggestion,
    build_review_conflicts,
    get_nested_value,
    normalize_additional,
    payload_from_extraction,
    set_nested_value,
    unresolved_conflict_fields,
    validate_shared_schema,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _load_conflicts(raw: str | None) -> list[ReviewConflict]:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        data = []
    return [ReviewConflict.model_validate(item) for item in data]


def _dump_conflicts(conflicts: list[ReviewConflict]) -> str:
    return json.dumps([c.model_dump() for c in conflicts])


def review_to_out(row: JobReview) -> ReviewOut:
    return ReviewOut(
        status=row.status.value,  # type: ignore[arg-type]
        payload=ReviewPayload.model_validate_json(row.payload_json),
        conflicts=_load_conflicts(row.conflicts_json),
        confirmed_at=row.confirmed_at,
        updated_at=row.updated_at,
        source_extraction_at=row.source_extraction_at,
    )


def seed_review_from_extraction(
    db: Session,
    job: Job,
    extraction: ExtractionOut,
) -> JobReview:
    """Create an initial draft review from extraction when none exists."""
    payload = payload_from_extraction(extraction)
    conflicts = build_review_conflicts(extraction, payload, previous=None)
    row = JobReview(
        job_id=job.id,
        status=ReviewStatus.draft,
        payload_json=payload.model_dump_json(),
        conflicts_json=_dump_conflicts(conflicts),
        source_extraction_at=extraction.extracted_at,
        confirmed_at=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def reconcile_review_after_extraction(
    db: Session,
    job: Job,
    extraction: ExtractionOut,
) -> JobReview:
    """
    After (re-)extraction: keep manual corrections, surface conflicts, clear confirmation.
    """
    existing = db.query(JobReview).filter(JobReview.job_id == job.id).one_or_none()
    if existing is None:
        return seed_review_from_extraction(db, job, extraction)

    payload = ReviewPayload.model_validate_json(existing.payload_json)
    extracted = {
        item.field: _norm(item.value)
        for item in extraction.fields
        if item.field in ALL_FIELDS_WITH_VCC
    }
    previous_conflicts = _load_conflicts(existing.conflicts_json)

    for field in ALL_FIELDS_WITH_VCC:
        reviewed_val = get_nested_value(payload, field)
        extracted_val = extracted.get(field)
        # Fill empty reviewed fields from a clear extraction value only.
        if reviewed_val is None and extracted_val is not None:
            set_nested_value(payload, field, extracted_val)

    apply_name_part_suggestions(payload)
    apply_gender_suggestion(payload)
    apply_registration_region_suggestion(payload)

    conflicts = build_review_conflicts(
        extraction,
        payload,
        previous=previous_conflicts,
    )

    existing.payload_json = payload.model_dump_json()
    existing.conflicts_json = _dump_conflicts(conflicts)
    existing.source_extraction_at = extraction.extracted_at
    existing.status = ReviewStatus.draft
    existing.confirmed_at = None
    db.add(existing)
    db.commit()
    db.refresh(existing)
    logger.info(
        "Reconciled review for job_id=%s conflicts=%s",
        job.id,
        len(conflicts),
    )
    return existing


def save_review_draft(
    db: Session,
    job: Job,
    body: ReviewSaveRequest,
) -> ReviewOut:
    if job.extraction is None or not job.extraction.payload_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Run extraction before saving a review",
        )

    row = db.query(JobReview).filter(JobReview.job_id == job.id).one_or_none()
    if row is None:
        extraction = ExtractionOut.model_validate_json(job.extraction.payload_json)
        row = seed_review_from_extraction(db, job, extraction)

    existing_conflicts = _load_conflicts(row.conflicts_json)
    ack_set = set(body.acknowledged_fields)
    updated_conflicts: list[ReviewConflict] = []
    for conflict in existing_conflicts:
        current_reviewed = get_nested_value(body.payload, conflict.field)
        updated_conflicts.append(
            ReviewConflict(
                field=conflict.field,
                reviewed_value=current_reviewed,
                extracted_value=conflict.extracted_value,
                acknowledged=conflict.acknowledged or conflict.field in ack_set,
                kind=conflict.kind,
                critical=conflict.critical,
                candidates=conflict.candidates,
                candidate_fingerprint=conflict.candidate_fingerprint,
            )
        )

    payload = body.payload.model_copy(deep=True)
    for field in ALL_FIELDS_WITH_VCC:
        set_nested_value(payload, field, get_nested_value(payload, field))
    normalize_additional(payload.additional)

    row.payload_json = payload.model_dump_json()
    row.conflicts_json = _dump_conflicts(updated_conflicts)
    row.status = ReviewStatus.draft
    row.confirmed_at = None
    db.add(row)
    if job.status not in {JobStatus.review, JobStatus.queued}:
        job.status = JobStatus.review
        db.add(job)
    db.commit()
    db.refresh(row)
    return review_to_out(row)


def confirm_review(db: Session, job: Job, body: ReviewSaveRequest) -> ReviewOut:
    draft = save_review_draft(db, job, body)
    row = db.query(JobReview).filter(JobReview.job_id == job.id).one()

    if job.extraction is not None and job.extraction.needs_refresh:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Documents changed after extraction. Re-run extraction before confirming.",
        )

    missing = validate_shared_schema(draft.payload, job.insurance_type)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Shared review schema is incomplete",
                "missing_fields": missing,
            },
        )

    unresolved = unresolved_conflict_fields(draft.conflicts, draft.payload)
    if unresolved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Resolve critical extraction conflicts before confirming",
                "unresolved_conflicts": unresolved,
            },
        )

    row.status = ReviewStatus.confirmed
    row.confirmed_at = _utcnow()
    db.add(row)
    job.status = JobStatus.review
    db.add(job)
    db.commit()
    db.refresh(row)
    return review_to_out(row)


def invalidate_confirmation_on_document_change(db: Session, job: Job) -> None:
    if job.review is None:
        return
    changed = False
    if job.review.status == ReviewStatus.confirmed:
        job.review.status = ReviewStatus.draft
        job.review.confirmed_at = None
        changed = True
    conflicts = _load_conflicts(job.review.conflicts_json)
    if any(c.acknowledged for c in conflicts):
        cleared = [
            c.model_copy(update={"acknowledged": False}) for c in conflicts
        ]
        job.review.conflicts_json = _dump_conflicts(cleared)
        changed = True
    if changed:
        db.add(job.review)
