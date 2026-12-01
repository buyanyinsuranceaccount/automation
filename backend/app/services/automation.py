"""Automation orchestration — dry-run + Fidelity Basic Information test."""

from __future__ import annotations

import asyncio
import json
import logging
import threading

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.automation.browser.sanitize import sanitize_log_message
from app.automation.browser.windows_loop import run_playwright_coroutine
from app.automation.fidelity.basic_info_test import run_basic_info_test
from app.automation.fidelity.case_prep import (
    FidelityBasicInfoCaseValues,
    FidelityVccCaseValues,
    prepare_basic_info_case_values,
    prepare_vcc_case_values,
)
from app.automation.fidelity.credentials import (
    FidelityPortalSettings,
    load_fidelity_portal_settings,
)
from app.automation.fidelity.plan_catalog import (
    DEFAULT_FIDELITY_PLAN_KEY,
    plan_key_from_coverage_preference,
    resolve_plan_option,
)
from app.automation.fidelity.plan_details_automation import run_plan_details_automation
from app.automation.fidelity.quotation_workflow import run_generate_quotation
from app.automation.fidelity.runtime import FidelityBrowserFoundation
from app.automation.fidelity.vcc_workflow import run_vcc_quotation, vcc_live_blockers
from app.automation.registry import get_adapter
from app.automation.schemas import (
    AutomationDryRunResponse,
    FieldActionResultOut,
    FidelityBasicInfoTestRequest,
    FidelityBasicInfoTestResponse,
    FidelityGenerateQuotationRequest,
    FidelityGenerateQuotationResponse,
    FidelityPlanDetailsRequest,
    FidelityPlanDetailsResponse,
    InsurerId,
)
from app.config import get_settings
from app.extraction_schema import MULKIYA_CATEGORIES
from app.insurance_types import (
    VCC_DEFAULT_PLAN_KEY,
    missing_document_categories,
)
from app.models import DocumentCategory
from app.models import InsuranceType, Job, ReviewStatus
from app.review_schema import ReviewConflict, ReviewPayload, unresolved_conflict_fields

logger = logging.getLogger(__name__)

# One live Fidelity Chromium session at a time (shared storage_state + headed window).
_FIDELITY_LIVE_LOCK = threading.Lock()
_FIDELITY_LIVE_OWNER: str | None = None


def _try_acquire_fidelity_live(owner: str) -> str | None:
    """
    Non-blocking lock for live portal runs.

    Returns None on success, or the owner string of the in-flight run on conflict.
    """
    global _FIDELITY_LIVE_OWNER
    acquired = _FIDELITY_LIVE_LOCK.acquire(blocking=False)
    if not acquired:
        return _FIDELITY_LIVE_OWNER or "another_operator"
    _FIDELITY_LIVE_OWNER = owner
    return None


def _release_fidelity_live() -> None:
    global _FIDELITY_LIVE_OWNER
    _FIDELITY_LIVE_OWNER = None
    try:
        _FIDELITY_LIVE_LOCK.release()
    except RuntimeError:
        pass


def require_uploaded_documents(job: Job) -> None:
    """Block a portal run until the documents this insurance type needs are uploaded."""
    uploaded = {doc.category for doc in job.documents}
    if uploaded & MULKIYA_CATEGORIES:
        uploaded.add(DocumentCategory.mulkiya)
    missing = missing_document_categories(job.insurance_type, uploaded)
    if missing:
        names = ", ".join(cat.value.replace("_", " ") for cat in missing)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Upload the required documents first: {names}.",
        )


def run_automation_dry_run(
    *,
    job: Job,
    insurer: InsurerId,
) -> AutomationDryRunResponse:
    """Validate prepared case data against an insurer adapter (no browser)."""
    require_uploaded_documents(job)
    if job.review is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No review found. Extract and confirm the case first.",
        )
    if job.review.status != ReviewStatus.confirmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Confirm the review before running automation dry-run.",
        )

    payload = ReviewPayload.model_validate_json(job.review.payload_json)
    conflicts = _load_review_conflicts(job)
    unresolved = unresolved_conflict_fields(conflicts, payload)
    if unresolved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unresolved critical conflicts: " + ", ".join(unresolved),
        )

    adapter = get_adapter(insurer)
    validation = adapter.validate_pre_submission(
        job_id=job.id,
        payload=payload,
        review_confirmed=True,
        insurance_type=getattr(job.insurance_type, "value", job.insurance_type),
    )
    return AutomationDryRunResponse(
        validation=validation,
        quotation=None,
        playwright_launched=False,
    )


def _load_review_conflicts(job: Job) -> list[ReviewConflict]:
    raw = getattr(job.review, "conflicts_json", None) or "[]"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[ReviewConflict] = []
    for item in data:
        try:
            out.append(ReviewConflict.model_validate(item))
        except Exception:  # noqa: BLE001
            continue
    return out


def _execute_basic_info_blocking(
    portal: FidelityPortalSettings,
    case_values: FidelityBasicInfoCaseValues,
    *,
    acknowledge_live_draft: bool,
):
    async def _run():
        foundation = FidelityBrowserFoundation()
        async with foundation.create_session() as session:
            return await run_basic_info_test(
                session=session,
                portal=portal,
                values=case_values,
                acknowledge_live_draft=acknowledge_live_draft,
            )

    return run_playwright_coroutine(_run)


async def run_fidelity_basic_info_test(
    *,
    job: Job,
    db: Session,
    body: FidelityBasicInfoTestRequest,
    operator_username: str,
) -> FidelityBasicInfoTestResponse:
    _ = db
    require_uploaded_documents(job)
    logger.info(
        sanitize_log_message(
            f"Fidelity basic-info test operator={operator_username} job_id={job.id}"
        )
    )
    blockers: list[str] = []
    warnings: list[str] = []
    portal = load_fidelity_portal_settings()
    if job.insurance_type == InsuranceType.buy_vcc:
        blockers.append(
            "This endpoint is Renewal-only. Use Generate Quotation for Buy → VCC jobs."
        )

    if not body.acknowledge_live_draft:
        blockers.append(
            "Operator must acknowledge that Basic Information may create or "
            "update a live Fidelity draft (acknowledge_live_draft=true)."
        )
    if job.review is None:
        blockers.append("No review found. Extract and confirm the case first.")
    elif job.review.status != ReviewStatus.confirmed:
        blockers.append("Confirm the review before running portal automation.")
    if not portal.live_enabled:
        blockers.append(
            "FIDELITY_PORTAL_LIVE_ENABLED is false — live Fidelity portal "
            "access is disabled on the server."
        )
    if not portal.credentials_present:
        blockers.append("Fidelity portal credentials are not configured.")

    case_values: FidelityBasicInfoCaseValues | None = None
    if job.review is not None:
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        conflicts = _load_review_conflicts(job)
        unresolved = unresolved_conflict_fields(conflicts, payload)
        if unresolved:
            blockers.append(
                "Unresolved critical conflicts: " + ", ".join(unresolved)
            )
        case_values = prepare_basic_info_case_values(payload)
        if case_values.missing_required:
            blockers.append(
                "Missing required fields: " + ", ".join(case_values.missing_required)
            )

    if blockers:
        return FidelityBasicInfoTestResponse(
            job_id=job.id,
            success=False,
            stopped_at="blocked",
            stage="blocked",
            playwright_launched=False,
            blockers=blockers,
            warnings=warnings,
            portal_url=portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
        )

    assert case_values is not None
    owner = f"basic-info:{job.id}:{operator_username}"
    busy = _try_acquire_fidelity_live(owner)
    if busy:
        return FidelityBasicInfoTestResponse(
            job_id=job.id,
            success=False,
            stopped_at="duplicate_run_blocked",
            stage="duplicate_run_blocked",
            playwright_launched=False,
            blockers=[
                "A Fidelity portal run is already in progress "
                f"({busy}). Wait for it to finish (or close Chromium) before starting another."
            ],
            warnings=warnings,
            portal_url=portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
        )

    try:
        try:
            run_result = await asyncio.to_thread(
                _execute_basic_info_blocking,
                portal,
                case_values,
                acknowledge_live_draft=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                sanitize_log_message(
                    f"Basic Information launch failed: {type(exc).__name__}"
                )
            )
            return FidelityBasicInfoTestResponse(
                job_id=job.id,
                success=False,
                stopped_at="launch_failed",
                stage="launch_failed",
                playwright_launched=False,
                errors=[f"Browser launch failed: {type(exc).__name__}"],
                portal_url=portal.portal_url,
                submit_clicked=False,
                print_clicked=False,
                payment_clicked=False,
            )

        data = run_result.to_sanitized_dict()
        return FidelityBasicInfoTestResponse(
            job_id=job.id,
            success=bool(data.get("success")),
            stopped_at=str(data.get("stopped_at") or "unknown"),
            playwright_launched=bool(data.get("playwright_launched")),
            session_reused=bool(data.get("session_reused")),
            session_saved=bool(data.get("session_saved")),
            mulem_error_seen=bool(data.get("mulem_error_seen")),
            mulem_dismissed=bool(data.get("mulem_dismissed")),
            proceeded_to_quote=bool(data.get("proceeded_to_quote")),
            basic_info_reached=bool(data.get("basic_info_reached")),
            next_clicked=bool(data.get("next_clicked")),
            errors=list(data.get("errors") or []),
            warnings=warnings + list(data.get("warnings") or []),
            blockers=list(data.get("blockers") or []),
            field_results=[
                FieldActionResultOut(
                    field_id=fr.get("field_id") or "",
                    status=fr.get("status") or "error",
                    detail=fr.get("detail"),
                )
                for fr in (data.get("field_results") or [])
                if isinstance(fr, dict)
            ],
            chassis_autofill_observed={
                str(k): bool(v)
                for k, v in (data.get("chassis_autofill_observed") or {}).items()
            },
            portal_url=data.get("portal_url") or portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
        )
    finally:
        _release_fidelity_live()


def _execute_plan_details_blocking(
    portal: FidelityPortalSettings,
    case_values: FidelityBasicInfoCaseValues,
    *,
    plan_key: str,
    coverage_preference: str | None,
    resume_from_plan_details: bool,
):
    async def _run():
        foundation = FidelityBrowserFoundation()
        async with foundation.create_session() as session:
            return await run_plan_details_automation(
                session=session,
                portal=portal,
                values=case_values,
                plan_key=plan_key,
                coverage_preference=coverage_preference,
                resume_from_plan_details=resume_from_plan_details,
            )

    return run_playwright_coroutine(_run)


async def run_fidelity_plan_details(
    *,
    job: Job,
    db: Session,
    body: FidelityPlanDetailsRequest,
    operator_username: str,
) -> FidelityPlanDetailsResponse:
    _ = db
    require_uploaded_documents(job)
    logger.info(
        sanitize_log_message(
            f"Fidelity plan-details operator={operator_username} job_id={job.id} "
            f"resume={body.resume_from_plan_details}"
        )
    )
    blockers: list[str] = []
    warnings: list[str] = []
    settings = get_settings()
    portal = load_fidelity_portal_settings()
    if job.insurance_type == InsuranceType.buy_vcc:
        blockers.append(
            "This endpoint is Renewal-only. Use Generate Quotation for Buy → VCC jobs."
        )

    if not body.acknowledge_live_draft:
        blockers.append(
            "acknowledge_live_draft required: confirm Plan Details may create "
            "or update a live Fidelity draft."
        )
    if job.review is None:
        blockers.append("No review found. Extract and confirm the case first.")
    elif job.review.status != ReviewStatus.confirmed:
        blockers.append("Confirm the review before Plan Details automation.")
    if not portal.live_enabled:
        blockers.append("Live Fidelity portal access is disabled on the server.")
    if not portal.credentials_present:
        blockers.append("Fidelity portal credentials are not configured.")

    payload: ReviewPayload | None = None
    case_values: FidelityBasicInfoCaseValues | None = None
    coverage_preference: str | None = None
    missing_fields: list[str] = []

    if job.review is not None and body.acknowledge_live_draft:
        try:
            payload = ReviewPayload.model_validate_json(job.review.payload_json)
        except Exception:  # noqa: BLE001
            blockers.append("Review payload is invalid or incomplete.")
            payload = None
        if payload is not None:
            conflicts = _load_review_conflicts(job)
            unresolved = unresolved_conflict_fields(conflicts, payload)
            if unresolved:
                blockers.append(
                    "Unresolved critical conflicts: " + ", ".join(unresolved)
                )
            case_values = prepare_basic_info_case_values(payload)
            missing_fields = list(case_values.missing_required)
            if missing_fields and not body.resume_from_plan_details:
                blockers.append(
                    "Missing required fields: " + ", ".join(missing_fields)
                )
            coverage_preference = payload.additional.coverage_preference

    default_key = (
        (body.plan_key or "").strip()
        or (getattr(settings, "fidelity_default_plan_key", None) or "")
        or plan_key_from_coverage_preference(coverage_preference)
        or DEFAULT_FIDELITY_PLAN_KEY
    )
    try:
        plan = resolve_plan_option(default_key)
    except ValueError as exc:
        blockers.append(str(exc))
        plan = resolve_plan_option(DEFAULT_FIDELITY_PLAN_KEY)

    if blockers:
        return FidelityPlanDetailsResponse(
            job_id=job.id,
            success=False,
            stopped_at="blocked",
            stage="blocked",
            playwright_launched=False,
            plan_label=plan.label,
            blockers=blockers,
            warnings=warnings,
            portal_url=portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
            comprehensive_selected=False,
        )

    assert case_values is not None
    owner = f"plan-details:{job.id}:{operator_username}"
    busy = _try_acquire_fidelity_live(owner)
    if busy:
        return FidelityPlanDetailsResponse(
            job_id=job.id,
            success=False,
            stopped_at="duplicate_run_blocked",
            stage="duplicate_run_blocked",
            playwright_launched=False,
            plan_label=plan.label,
            blockers=[
                "A Fidelity portal run is already in progress "
                f"({busy}). Wait for it to finish (or close Chromium) before starting another."
            ],
            warnings=warnings,
            portal_url=portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
            comprehensive_selected=False,
        )

    try:
        try:
            run_result = await asyncio.to_thread(
                _execute_plan_details_blocking,
                portal,
                case_values,
                plan_key=plan.key,
                coverage_preference=coverage_preference,
                resume_from_plan_details=bool(body.resume_from_plan_details),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                sanitize_log_message(
                    f"Plan Details launch failed: {type(exc).__name__}"
                )
            )
            return FidelityPlanDetailsResponse(
                job_id=job.id,
                success=False,
                stopped_at="launch_failed",
                stage="launch_failed",
                playwright_launched=False,
                plan_label=plan.label,
                errors=[f"Browser launch failed: {type(exc).__name__}"],
                portal_url=portal.portal_url,
                submit_clicked=False,
                print_clicked=False,
                payment_clicked=False,
                comprehensive_selected=False,
            )

        data = run_result.to_sanitized_dict()
        return FidelityPlanDetailsResponse(
            job_id=job.id,
            success=bool(data.get("success")),
            stopped_at=str(data.get("stopped_at") or "unknown"),
            stage=str(data.get("stage") or "unknown"),
            progress=list(data.get("progress") or []),
            playwright_launched=bool(data.get("playwright_launched")),
            session_reused=bool(data.get("session_reused")),
            session_saved=bool(data.get("session_saved")),
            resumed_from_plan_details=bool(data.get("resumed_from_plan_details")),
            plan_key=str(data.get("plan_key") or plan.key),
            plan_label=str(data.get("plan_label") or plan.label),
            plan_selected=bool(data.get("plan_selected")),
            comprehensive_selected=False,
            plan_details_reached=bool(data.get("plan_details_reached")),
            additional_details_reached=bool(data.get("additional_details_reached")),
            next_clicked=bool(data.get("next_clicked")),
            net_to_pay=data.get("net_to_pay"),
            quotation_reference=data.get("quotation_reference"),
            human_action_required=data.get("human_action_required"),
            errors=list(data.get("errors") or []),
            warnings=warnings + list(data.get("warnings") or []),
            blockers=list(data.get("blockers") or []),
            portal_url=data.get("portal_url") or portal.portal_url,
            submit_clicked=False,
            print_clicked=False,
            payment_clicked=False,
        )
    finally:
        _release_fidelity_live()


def _execute_generate_quotation_blocking(
    portal: FidelityPortalSettings,
    case_values: FidelityBasicInfoCaseValues,
    *,
    job_id: str,
    pdf_dir,
    plan_key: str,
    coverage_preference: str | None,
    resume: bool,
    acknowledge_submit_quotation: bool,
):
    """One-shot Generate Quotation — no parked Resume sessions."""

    async def _run():
        from dataclasses import replace

        foundation = FidelityBrowserFoundation()
        async with foundation.create_session() as session:
            # Never leave Chromium parked/blank; close after the one run.
            session.config = replace(
                session.config,
                keep_open_until_closed=False,
                keep_open_ms=min(int(session.config.keep_open_ms or 0), 12_000)
                or 8_000,
            )
            return await run_generate_quotation(
                session=session,
                portal=portal,
                values=case_values,
                job_id=job_id,
                pdf_dir=pdf_dir,
                plan_key=plan_key,
                coverage_preference=coverage_preference,
                resume=False,  # always full one-shot path
                acknowledge_submit_quotation=acknowledge_submit_quotation,
            )

    return run_playwright_coroutine(_run)


def _execute_vcc_quotation_blocking(
    portal: FidelityPortalSettings,
    case_values: FidelityVccCaseValues,
    *,
    job_id: str,
    pdf_dir,
    plan_key: str,
    acknowledge_submit_quotation: bool,
):
    """One-shot Buy → VCC run (no parked sessions)."""

    async def _run():
        from dataclasses import replace

        foundation = FidelityBrowserFoundation()
        async with foundation.create_session() as session:
            session.config = replace(
                session.config,
                keep_open_until_closed=False,
                keep_open_ms=min(int(session.config.keep_open_ms or 0), 12_000)
                or 8_000,
            )
            return await run_vcc_quotation(
                session=session,
                portal=portal,
                values=case_values,
                job_id=job_id,
                pdf_dir=pdf_dir,
                plan_key=plan_key,
                acknowledge_submit_quotation=acknowledge_submit_quotation,
            )

    return run_playwright_coroutine(_run)


async def _run_fidelity_vcc_generate_quotation(
    *,
    job: Job,
    body: FidelityGenerateQuotationRequest,
    operator_username: str,
) -> FidelityGenerateQuotationResponse:
    """
    Buy → VCC Generate Quotation.

    Differences from Renewal: Motor Comprehensive Non-High Value is selected
    automatically and there is no Print step unless the portal offers one. Like
    Renewal it is one-shot: the run always ends at Submit Quotation → Summary. A
    referral is reported (with its reasons), NEVER submitted; no payment, no policy.
    One quotation per job is enforced by a done-marker.
    """
    approve = True  # one-shot (the request's acknowledge_submit_quotation is not needed)
    logger.info(
        sanitize_log_message(
            f"Fidelity VCC generate-quotation operator={operator_username} "
            f"job_id={job.id} approved={approve}"
        )
    )
    blockers: list[str] = []
    warnings: list[str] = []
    settings = get_settings()
    portal = load_fidelity_portal_settings()
    plan_key = (body.plan_key or "").strip() or VCC_DEFAULT_PLAN_KEY

    def _blocked(extra: list[str]) -> FidelityGenerateQuotationResponse:
        label = "Motor Comprehensive Non-High Value"
        try:
            label = resolve_plan_option(plan_key).label
        except ValueError:
            pass
        return FidelityGenerateQuotationResponse(
            job_id=job.id,
            insurance_type=InsuranceType.buy_vcc.value,
            success=False,
            stopped_at="blocked",
            stage="blocked",
            playwright_launched=False,
            plan_label=label,
            blockers=extra,
            warnings=warnings,
            portal_url=portal.portal_url,
        )

    if not body.acknowledge_live_draft:
        blockers.append(
            "Confirm that Generate Quotation may create or update a live Fidelity draft."
        )
    if job.review is None:
        blockers.append("No review found. Extract and confirm the case first.")
    elif job.review.status != ReviewStatus.confirmed:
        blockers.append("Confirm the review before generating a quotation.")
    if not portal.live_enabled:
        blockers.append("Live Fidelity portal access is disabled on the server.")
    if not portal.credentials_present:
        blockers.append("Fidelity portal credentials are not configured.")
    blockers.extend(vcc_live_blockers(settings.fidelity_vcc_live_verified))

    case_values: FidelityVccCaseValues | None = None
    if job.review is not None:
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        unresolved = unresolved_conflict_fields(_load_review_conflicts(job), payload)
        if unresolved:
            blockers.append("Unresolved critical conflicts: " + ", ".join(unresolved))
        case_values = prepare_vcc_case_values(payload)
        if case_values.missing_required:
            blockers.append(
                "Missing required fields: " + ", ".join(case_values.missing_required)
            )

    try:
        plan = resolve_plan_option(plan_key)
    except ValueError as exc:
        blockers.append(str(exc))
        plan = resolve_plan_option(VCC_DEFAULT_PLAN_KEY)

    if blockers:
        return _blocked(blockers)

    assert case_values is not None
    pdf_dir = settings.data_dir / "quotations" / job.id
    pdf_dir.mkdir(parents=True, exist_ok=True)

    owner = f"generate-vcc-quotation:{job.id}:{operator_username}"
    busy = _try_acquire_fidelity_live(owner)
    if busy:
        return _blocked(
            [
                "A Fidelity portal run is already in progress "
                f"({busy}). Wait for it to finish before starting another."
            ]
        )

    try:
        try:
            run_result = await asyncio.to_thread(
                _execute_vcc_quotation_blocking,
                portal,
                case_values,
                job_id=job.id,
                pdf_dir=pdf_dir,
                plan_key=plan.key,
                acknowledge_submit_quotation=approve,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                sanitize_log_message(f"VCC quotation launch failed: {type(exc).__name__}")
            )
            return FidelityGenerateQuotationResponse(
                job_id=job.id,
                insurance_type=InsuranceType.buy_vcc.value,
                success=False,
                stopped_at="launch_failed",
                stage="launch_failed",
                playwright_launched=False,
                plan_label=plan.label,
                errors=[f"Browser launch failed: {type(exc).__name__}"],
                portal_url=portal.portal_url,
            )

        data = run_result.to_sanitized_dict()
        pdf_rel = data.get("pdf_relative_path")
        return FidelityGenerateQuotationResponse(
            job_id=job.id,
            insurance_type=InsuranceType.buy_vcc.value,
            success=bool(data.get("success")),
            stopped_at=str(data.get("stopped_at") or "unknown"),
            stage=str(data.get("stage") or "unknown"),
            progress=list(data.get("progress") or []),
            playwright_launched=bool(data.get("playwright_launched")),
            plan_label=str(data.get("plan_label") or plan.label),
            plan_selected=bool(data.get("plan_selected")),
            net_to_pay=data.get("net_to_pay"),
            quotation_reference=data.get("quotation_reference"),
            quotation_status=data.get("quotation_status"),
            outcome=data.get("outcome"),
            referral_reasons=list(data.get("referral_reasons") or []),
            summary_captured=bool(data.get("summary_captured")),
            # True only when the approved run clicked Submit Quotation on Plan
            # Details. The referral submit and payment are never clicked.
            submit_clicked=bool(data.get("submit_clicked")),
            print_clicked=bool(data.get("print_clicked")),
            payment_clicked=False,
            awaiting_submit_approval=bool(data.get("awaiting_submit_approval")),
            pdf_relative_path=pdf_rel,
            pdf_available=bool(pdf_rel),
            human_action_required=data.get("human_action_required"),
            errors=list(data.get("errors") or []),
            warnings=warnings + list(data.get("warnings") or []),
            blockers=list(data.get("blockers") or []),
            portal_url=data.get("portal_url") or portal.portal_url,
        )
    finally:
        _release_fidelity_live()


async def run_fidelity_generate_quotation(
    *,
    job: Job,
    db: Session,
    body: FidelityGenerateQuotationRequest,
    operator_username: str,
) -> FidelityGenerateQuotationResponse:
    """Customer-facing Generate Quotation — single end-to-end portal run."""
    _ = db
    require_uploaded_documents(job)
    if job.insurance_type == InsuranceType.buy_vcc:
        return await _run_fidelity_vcc_generate_quotation(
            job=job, body=body, operator_username=operator_username
        )
    # Always Submit→Print in one run (no Resume / second approval).
    acknowledge_submit = True
    logger.info(
        sanitize_log_message(
            f"Fidelity generate-quotation operator={operator_username} "
            f"job_id={job.id} submit={acknowledge_submit} "
            f"resume=False"
        )
    )

    blockers: list[str] = []
    warnings: list[str] = []
    settings = get_settings()
    portal = load_fidelity_portal_settings()

    if not body.acknowledge_live_draft:
        blockers.append(
            "Confirm that Generate Quotation may create or update a live Fidelity draft."
        )
    if job.review is None:
        blockers.append("No review found. Extract and confirm the case first.")
    elif job.review.status != ReviewStatus.confirmed:
        blockers.append("Confirm the review before generating a quotation.")
    if not portal.live_enabled:
        blockers.append("Live Fidelity portal access is disabled on the server.")
    if not portal.credentials_present:
        blockers.append("Fidelity portal credentials are not configured.")

    payload: ReviewPayload | None = None
    case_values: FidelityBasicInfoCaseValues | None = None
    coverage_preference: str | None = None
    missing_fields: list[str] = []

    if job.review is not None:
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        conflicts = _load_review_conflicts(job)
        unresolved = unresolved_conflict_fields(conflicts, payload)
        if unresolved:
            blockers.append(
                "Unresolved critical conflicts: " + ", ".join(unresolved)
            )
        case_values = prepare_basic_info_case_values(payload)
        missing_fields = list(case_values.missing_required)
        if missing_fields:
            blockers.append(
                "Missing required fields: " + ", ".join(missing_fields)
            )
        coverage_preference = payload.additional.coverage_preference

    default_key = (
        (body.plan_key or "").strip()
        or (getattr(settings, "fidelity_default_plan_key", None) or "")
        or plan_key_from_coverage_preference(coverage_preference)
        or DEFAULT_FIDELITY_PLAN_KEY
    )
    try:
        plan = resolve_plan_option(default_key)
    except ValueError as exc:
        blockers.append(str(exc))
        plan = resolve_plan_option(DEFAULT_FIDELITY_PLAN_KEY)

    if blockers:
        return FidelityGenerateQuotationResponse(
            job_id=job.id,
            success=False,
            stopped_at="blocked",
            stage="blocked",
            playwright_launched=False,
            plan_label=plan.label,
            blockers=blockers,
            warnings=warnings,
            portal_url=portal.portal_url,
        )

    assert case_values is not None
    pdf_dir = settings.data_dir / "quotations" / job.id
    pdf_dir.mkdir(parents=True, exist_ok=True)

    owner = f"generate-quotation:{job.id}:{operator_username}"
    busy = _try_acquire_fidelity_live(owner)
    if busy:
        return FidelityGenerateQuotationResponse(
            job_id=job.id,
            success=False,
            stopped_at="duplicate_run_blocked",
            stage="duplicate_run_blocked",
            playwright_launched=False,
            plan_label=plan.label,
            blockers=[
                "A Fidelity portal run is already in progress "
                f"({busy}). Close any blank Chromium window, wait a few seconds, "
                "then click Generate Quotation once."
            ],
            warnings=warnings,
            portal_url=portal.portal_url,
        )

    try:
        try:
            run_result = await asyncio.to_thread(
                _execute_generate_quotation_blocking,
                portal,
                case_values,
                job_id=job.id,
                pdf_dir=pdf_dir,
                plan_key=plan.key,
                coverage_preference=coverage_preference,
                resume=False,
                acknowledge_submit_quotation=acknowledge_submit,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                sanitize_log_message(
                    f"Generate Quotation launch failed: {type(exc).__name__}"
                )
            )
            return FidelityGenerateQuotationResponse(
                job_id=job.id,
                success=False,
                stopped_at="launch_failed",
                stage="launch_failed",
                playwright_launched=False,
                plan_label=plan.label,
                errors=[f"Browser launch failed: {type(exc).__name__}"],
                portal_url=portal.portal_url,
            )

        data = run_result.to_sanitized_dict()
        pdf_rel = data.get("pdf_relative_path")
        return FidelityGenerateQuotationResponse(
            job_id=job.id,
            success=bool(data.get("success")),
            stopped_at=str(data.get("stopped_at") or "unknown"),
            stage=str(data.get("stage") or "unknown"),
            progress=list(data.get("progress") or []),
            playwright_launched=bool(data.get("playwright_launched")),
            plan_label=str(data.get("plan_label") or plan.label),
            plan_selected=bool(data.get("plan_selected")),
            net_to_pay=data.get("net_to_pay"),
            quotation_reference=data.get("quotation_reference"),
            quotation_status=data.get("quotation_status"),
            summary_captured=bool(data.get("summary_captured")),
            submit_clicked=bool(data.get("submit_clicked")),
            print_clicked=bool(data.get("print_clicked")),
            payment_clicked=False,
            awaiting_submit_approval=False,
            pdf_relative_path=pdf_rel,
            pdf_available=bool(pdf_rel),
            human_action_required=None,
            errors=list(data.get("errors") or []),
            warnings=warnings + list(data.get("warnings") or []),
            blockers=list(data.get("blockers") or []),
            portal_url=data.get("portal_url") or portal.portal_url,
        )
    finally:
        _release_fidelity_live()
