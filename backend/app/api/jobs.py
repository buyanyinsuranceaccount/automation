from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload

from app.auth import get_current_username
from app.automation.schemas import (
    AutomationDryRunRequest,
    AutomationDryRunResponse,
    FidelityBasicInfoTestRequest,
    FidelityBasicInfoTestResponse,
    FidelityGenerateQuotationRequest,
    FidelityGenerateQuotationResponse,
    FidelityPlanDetailsRequest,
    FidelityPlanDetailsResponse,
)
from app.config import Settings, get_settings
from app.db import get_db
from app.insurance_types import (
    ALLOWED_UPLOAD_CATEGORIES,
    INSURANCE_TYPE_LABELS,
    coerce_insurance_type,
)
from app.models import Document, Job, JobStatus, ReviewStatus
from app.review_schema import ReviewSaveRequest
from app.schemas import DocumentOut, ExtractionStatsOut, JobCreate, JobOut, job_to_out
from app.services.automation import (
    run_automation_dry_run,
    run_fidelity_basic_info_test,
    run_fidelity_generate_quotation,
    run_fidelity_plan_details,
)
from app.services.extract import run_job_extraction
from app.services.review import (
    confirm_review,
    invalidate_confirmation_on_document_change,
    save_review_draft,
)
from app.services.storage import parse_category, save_upload

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _get_job_or_404(db: Session, job_id: str) -> Job:
    job = (
        db.query(Job)
        .options(
            joinedload(Job.documents),
            joinedload(Job.extraction),
            joinedload(Job.review),
        )
        .filter(Job.id == job_id)
        .first()
    )
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


def _is_duplicate(job: Job, filename: str, category, size_bytes: int) -> bool:
    target = filename.casefold().strip()
    for doc in job.documents:
        if (
            doc.category == category
            and doc.original_filename.casefold().strip() == target
            and doc.size_bytes == size_bytes
        ):
            return True
    return False


@router.post("", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def create_job(
    body: JobCreate | None = None,
    db: Session = Depends(get_db),
    _user: str = Depends(get_current_username),
) -> JobOut:
    payload = body or JobCreate()
    job = Job(
        status=JobStatus.created,
        notes=payload.notes,
        insurance_type=payload.insurance_type,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job_to_out(_get_job_or_404(db, job.id))


@router.get("/{job_id}", response_model=JobOut)
def get_job(
    job_id: str,
    db: Session = Depends(get_db),
    _user: str = Depends(get_current_username),
) -> JobOut:
    return job_to_out(_get_job_or_404(db, job_id))


@router.post(
    "/{job_id}/documents",
    response_model=list[DocumentOut],
    status_code=status.HTTP_201_CREATED,
)
async def upload_documents(
    job_id: str,
    categories: list[str] = Form(...),
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _user: str = Depends(get_current_username),
) -> list[Document]:
    job = _get_job_or_404(db, job_id)

    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one file is required",
        )
    if len(files) != len(categories):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Each file must have a matching category entry",
        )

    remaining = settings.max_documents_per_job - len(job.documents)
    if len(files) > remaining:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Upload would exceed max of {settings.max_documents_per_job} "
                f"documents per job ({len(job.documents)} already uploaded)"
            ),
        )

    parsed_categories = [parse_category(value) for value in categories]
    allowed_categories = ALLOWED_UPLOAD_CATEGORIES[
        coerce_insurance_type(job.insurance_type)
    ]
    for category in parsed_categories:
        if category not in allowed_categories:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Document category '{category.value}' is not available for "
                    f"{INSURANCE_TYPE_LABELS[coerce_insurance_type(job.insurance_type)]} "
                    "jobs."
                ),
            )

    saved: list[Document] = []
    had_extraction = job.extraction is not None and bool(job.extraction.payload_json)
    try:
        for upload, category in zip(files, parsed_categories, strict=True):
            (
                original_filename,
                stored_filename,
                relative_path,
                size_bytes,
                content_type,
                content_sha256,
            ) = await save_upload(
                job_id=job.id,
                upload=upload,
                category=category,
                settings=settings,
            )
            if _is_duplicate(job, original_filename, category, size_bytes):
                absolute = settings.data_dir / relative_path
                if absolute.is_file():
                    absolute.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"A document named '{original_filename}' with category "
                        f"'{category.value}' and the same size is already on this job"
                    ),
                )

            doc = Document(
                job_id=job.id,
                category=category,
                original_filename=original_filename,
                stored_filename=stored_filename,
                relative_path=relative_path,
                content_type=content_type,
                size_bytes=size_bytes,
                content_sha256=content_sha256,
            )
            db.add(doc)
            saved.append(doc)
            job.documents.append(doc)

        job.status = JobStatus.uploaded
        if had_extraction and job.extraction is not None:
            job.extraction.needs_refresh = True
            db.add(job.extraction)
        invalidate_confirmation_on_document_change(db, job)
        db.commit()
        for doc in saved:
            db.refresh(doc)
    except Exception:
        db.rollback()
        raise

    return saved


@router.post("/{job_id}/extract", response_model=JobOut)
def extract_job(
    job_id: str,
    force: bool = False,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _user: str = Depends(get_current_username),
) -> JobOut:
    """
    Run OpenAI extraction incrementally.

    By default only new/changed/failed/cache-invalid documents call OpenAI.
    Pass force=true to re-extract every extractable document.
    """
    job = _get_job_or_404(db, job_id)
    result, stats = run_job_extraction(
        job=job, db=db, settings=settings, force=force
    )
    out = job_to_out(_get_job_or_404(db, job_id))
    out.extraction_stats = ExtractionStatsOut(**stats)
    return out


@router.put("/{job_id}/review", response_model=JobOut)
def put_review(
    job_id: str,
    body: ReviewSaveRequest,
    db: Session = Depends(get_db),
    _user: str = Depends(get_current_username),
) -> JobOut:
    job = _get_job_or_404(db, job_id)
    save_review_draft(db, job, body)
    return job_to_out(_get_job_or_404(db, job_id))


@router.post("/{job_id}/review/confirm", response_model=JobOut)
def post_confirm_review(
    job_id: str,
    body: ReviewSaveRequest,
    db: Session = Depends(get_db),
    _user: str = Depends(get_current_username),
) -> JobOut:
    job = _get_job_or_404(db, job_id)
    confirm_review(db, job, body)
    return job_to_out(_get_job_or_404(db, job_id))


@router.post(
    "/{job_id}/automation/dry-run",
    response_model=AutomationDryRunResponse,
)
def post_automation_dry_run(
    job_id: str,
    body: AutomationDryRunRequest | None = None,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
) -> AutomationDryRunResponse:
    """
    Pre-submission validation for insurer automation.

    Requires an authenticated operator and a confirmed review.
    Does not launch a browser or submit a quotation.
    """
    job = _get_job_or_404(db, job_id)
    # Single shared operator account — any valid JWT is the authorized operator.
    _ = username

    if job.review is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No review found. Extract and confirm the case before dry-run.",
        )
    if job.review.status != ReviewStatus.confirmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Review is not confirmed. Confirm the case before automation dry-run.",
        )

    request = body or AutomationDryRunRequest()
    return run_automation_dry_run(
        job=job,
        insurer=request.insurer,
    )


@router.post(
    "/{job_id}/automation/fidelity-basic-info-test",
    response_model=FidelityBasicInfoTestResponse,
)
async def post_fidelity_basic_info_test(
    job_id: str,
    body: FidelityBasicInfoTestRequest,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
) -> FidelityBasicInfoTestResponse:
    """
    Authorized Fidelity United portal test.

    Logs in, fills Renew → Proceed (may create a live draft), dismisses Mulem,
    fills Basic Information, then clicks wizard Next once.
    Never submits a quotation, prints documents, or triggers payment.
    Requires acknowledge_live_draft=true and FIDELITY_PORTAL_LIVE_ENABLED=true.

    Async so Playwright launches on the server event loop (required on Windows).
    """
    job = _get_job_or_404(db, job_id)
    return await run_fidelity_basic_info_test(
        job=job,
        db=db,
        body=body,
        operator_username=username,
    )


@router.post(
    "/{job_id}/automation/fidelity-plan-details",
    response_model=FidelityPlanDetailsResponse,
)
async def post_fidelity_plan_details(
    job_id: str,
    body: FidelityPlanDetailsRequest,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
) -> FidelityPlanDetailsResponse:
    """
    Authorized Fidelity Plan Details automation (MVP: Motor Third Party Liability).

    Selects the configured plan (default TPL), opens Additional Details, captures
    premium / Net to Pay, then stops. Never submits, prints, or pays.
    Set resume_from_plan_details=true to continue after Basic Info human intervention.
    """
    job = _get_job_or_404(db, job_id)
    return await run_fidelity_plan_details(
        job=job,
        db=db,
        body=body,
        operator_username=username,
    )


@router.post(
    "/{job_id}/automation/fidelity-generate-quotation",
    response_model=FidelityGenerateQuotationResponse,
)
async def post_fidelity_generate_quotation(
    job_id: str,
    body: FidelityGenerateQuotationRequest,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
) -> FidelityGenerateQuotationResponse:
    """
    Generate Quotation: Basic Info → TPL Plan Details → Additional Details →
    Previous → (optional Submit with explicit approval) → Summary → Print PDF.

    Without acknowledge_submit_quotation the run stops after premium capture.
    Never pays or issues a policy.
    """
    job = _get_job_or_404(db, job_id)
    return await run_fidelity_generate_quotation(
        job=job,
        db=db,
        body=body,
        operator_username=username,
    )


@router.get("/{job_id}/quotations/{filename}")
def get_quotation_pdf(
    job_id: str,
    filename: str,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Download a quotation PDF previously saved for this job."""
    _ = username
    _get_job_or_404(db, job_id)

    safe_name = Path(filename).name
    if safe_name != filename or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid quotation filename",
        )
    if not safe_name.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF quotation files can be downloaded",
        )

    absolute = (settings.data_dir / "quotations" / job_id / safe_name).resolve()
    root = (settings.data_dir / "quotations" / job_id).resolve()
    try:
        absolute.relative_to(root)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid quotation path",
        ) from exc
    if not absolute.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Quotation PDF not found",
        )
    return FileResponse(
        path=absolute,
        media_type="application/pdf",
        filename=safe_name,
    )
