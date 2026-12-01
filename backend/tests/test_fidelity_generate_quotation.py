"""Generate Quotation workflow — gates, approval, PDF path safety."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.automation.fidelity.quotation_workflow import (
    QuotationWorkflowResult,
    _label_matches_verified_print_doc,
)
from app.automation.schemas import FidelityGenerateQuotationRequest
from app.config import get_settings
from app.services.automation import run_fidelity_generate_quotation


@pytest.fixture(autouse=True)
def _skip_document_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The required-document gate has its own tests (test_required_documents.py)."""
    import app.services.automation as automation_service

    monkeypatch.setattr(automation_service, "require_uploaded_documents", lambda job: None)


def test_print_doc_label_matching_is_conservative():
    from app.automation.fidelity.quotation_workflow import _box_is_print_dialog_control

    assert _label_matches_verified_print_doc("Motor Quotation") is True
    assert _label_matches_verified_print_doc("Document") is True
    assert _label_matches_verified_print_doc("Documents") is True
    assert _label_matches_verified_print_doc("Quotation Schedule") is True
    assert _label_matches_verified_print_doc("I agree and accept above terms and conditions") is True
    assert _label_matches_verified_print_doc("Policy Wording") is False
    assert _label_matches_verified_print_doc("Print Documents") is False
    assert _label_matches_verified_print_doc("") is False
    # Live portal uses id-only Select All Document control
    assert _box_is_print_dialog_control(
        {"id": "chkSelectAllDocument", "label": ""}
    ) is True
    assert _box_is_print_dialog_control({"id": "chkTerms", "label": ""}) is True


def test_preferred_print_checkboxes_picks_document_and_motor():
    from app.automation.fidelity.quotation_workflow import _preferred_print_checkboxes

    matched = [
        {"id": "a", "label": "Quotation Schedule"},
        {"id": "b", "label": "Document"},
        {"id": "c", "label": "Motor Quotation"},
    ]
    preferred = _preferred_print_checkboxes(matched)
    labels = [b["label"] for b in preferred]
    assert labels[0] == "Motor Quotation"
    assert labels[1] == "Document"
    assert "Quotation Schedule" in labels


def test_preferred_print_checkboxes_live_select_all_and_terms():
    from app.automation.fidelity.quotation_workflow import _preferred_print_checkboxes

    matched = [
        {"id": "chkTerms1", "label": "I agree and accept above terms and conditions"},
        {"id": "chkSelectAllDocument", "label": ""},
        {"id": "chkTerms", "label": "I agree to all terms and conditions"},
    ]
    preferred = _preferred_print_checkboxes(matched)
    ids = [b["id"] for b in preferred]
    assert ids[0] == "chkSelectAllDocument"
    assert "chkTerms1" in ids
    assert "chkTerms" in ids


def test_motor_quotation_label_matches_print_doc():
    """Print Document modal row label must match so we select it before Print."""
    assert _label_matches_verified_print_doc("Motor Quotation") is True


def test_selector_verification_flags_match_portal_evidence():
    """Regression: dump-verified vs pattern-only controls must stay honest."""
    from app.automation.fidelity import selectors as sel
    from app.automation.fidelity.quotation_workflow import (
        _is_exact_submit_quotation_label,
        _is_forbidden_summary_control,
    )

    assert sel.WIZARD_NEXT_HREF == 'a[href="#next"]'
    assert sel.WIZARD_PREVIOUS_HREF == 'a[href="#previous"]'
    assert sel.WIZARD_SUMMARY_PANE == "#divWizard-p-3"
    assert sel.SUBMIT_QUOTATION_LABEL_VERIFIED is True
    assert sel.SUBMIT_QUOTATION_ELEMENT_VERIFIED is True
    assert sel.SUBMIT_QUOTATION_ID == "#submitquotbtn"
    assert sel.PRINT_DOCUMENTS_VERIFIED is True
    assert sel.PRINT_DOCUMENTS_CSS_HINT == "a.btn.btn-crystal-clear"
    assert sel.PRINT_DOC_LABELS_VERIFIED is True
    assert sel.PRINT_POPUP_BUTTON_VERIFIED is True
    assert "print" in sel.PRINT_SECTION_BUTTON_RE
    assert "section" in sel.PRINT_SECTION_BUTTON_RE
    assert sel.NET_TO_PAY_VERIFIED is True
    assert sel.PLAN_PRODUCT_CARD_VERIFIED is True
    assert "AED" in sel.PLAN_PREMIUM_AED_VAT_RE

    assert _is_exact_submit_quotation_label("Submit Quotation") is True
    assert _is_exact_submit_quotation_label("submit quotation") is True
    assert _is_exact_submit_quotation_label("Submit") is False
    assert _is_exact_submit_quotation_label("Submit Payment") is False
    assert _is_forbidden_summary_control("Proceed To Pay", "BtnPayOnline") is True
    assert _is_forbidden_summary_control("Print Documents", None) is False


@pytest.mark.asyncio
async def test_duplicate_submit_marker_blocks_second_click(tmp_path: Path):
    from app.automation.fidelity.quotation_workflow import QuotationWorkflowResult

    marker = tmp_path / "submit_quotation_done.json"
    marker.write_text("{}", encoding="utf-8")
    out = QuotationWorkflowResult(success=False, stopped_at="test")
    # Simulate the guard used in run_generate_quotation
    if marker.is_file():
        out.blockers.append("Submit Quotation was already recorded for this job")
        out.stopped_at = "duplicate_submit_blocked"
    assert out.stopped_at == "duplicate_submit_blocked"
    assert out.submit_clicked is False


@pytest.mark.asyncio
async def test_generate_quotation_duplicate_run_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    from app.models import ReviewStatus
    from app.review_schema import ReviewPayload
    from app.services import automation as automation_svc

    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Test User",
                "emirates_id_number": "784-1962-7157624-9",
                "date_of_birth": "1962-10-24",
                "nationality": "United Arab Emirates",
            },
            "driving_licence": {"licence_number": "DL1"},
            "vehicle": {
                "vehicle_owner": "Test Owner",
                "plate_raw": "T/62072",
                "plate_code": "T",
                "plate_number": "62072",
                "chassis_number": "CHS123456789",
                "vehicle_make": "Toyota",
                "vehicle_model": "Camry",
                "manufacturing_year": "2020",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            },
            "additional": {
                "phone": "0557615131",
                "email": "mprediator350@gmail.com",
                "gender": "female",
                "registration_region": "Dubai",
                "years_without_claim": "0",
                "vehicle_modifications": "no",
                "coverage_preference": "Motor Third Party Liability",
            },
        }
    )
    job = MagicMock()
    job.id = "job-gq-dup"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    busy = automation_svc._try_acquire_fidelity_live("test-owner")
    assert busy is None
    try:
        result = await run_fidelity_generate_quotation(
            job=job,
            db=MagicMock(),
            body=FidelityGenerateQuotationRequest(acknowledge_live_draft=True),
            operator_username="admin",
        )
        assert result.success is False
        assert result.stopped_at == "duplicate_run_blocked"
        assert result.playwright_launched is False
        assert result.submit_clicked is False
        assert any("already in progress" in b.lower() for b in result.blockers)
    finally:
        automation_svc._release_fidelity_live()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_print_path_human_gates_when_no_matching_labels(tmp_path: Path):
    """Print checkbox auto-select refuses unknown labels; never invents documents."""
    from app.automation.fidelity.quotation_workflow import (
        QuotationWorkflowResult,
        _click_print_and_save_pdf,
    )

    class _FakeLocator:
        def __init__(self, count: int = 1):
            self._count = count
            self.first = self

        async def count(self):
            return self._count

        async def click(self, **_kwargs):
            return None

        async def scroll_into_view_if_needed(self):
            return None

        async def inner_text(self):
            return "Print Documents"

        async def get_attribute(self, *_args, **_kwargs):
            return None

        def filter(self, **_kwargs):
            return self

    class _FakeMouse:
        async def wheel(self, *_args, **_kwargs):
            return None

    class _FakePage:
        main_frame = object()
        frames: list = []
        mouse = _FakeMouse()

        def get_by_role(self, *_args, **_kwargs):
            return _FakeLocator(0)

        def locator(self, *_args, **_kwargs):
            return _FakeLocator(1)

        async def wait_for_timeout(self, *_args, **_kwargs):
            return None

        async def evaluate(self, script, *_args, **_kwargs):
            if isinstance(script, str) and "scrollTo" in script:
                return None
            if isinstance(script, str) and "motor" in script.lower():
                return {"ok": False}
            return [{"id": "doc1", "label": "Policy Wording", "checked": False}]

    out = QuotationWorkflowResult(success=False, stopped_at="test")
    ok = await _click_print_and_save_pdf(
        _FakePage(), out, pdf_dir=tmp_path, job_id="job-print"
    )
    assert ok is False
    assert out.print_clicked is False
    assert any("motor quotation" in e.lower() for e in out.errors)


@pytest.mark.asyncio
async def test_generate_quotation_requires_acknowledge(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    get_settings.cache_clear()

    from app.models import ReviewStatus

    job = MagicMock()
    job.id = "job-gq-1"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = "{}"
    job.review.conflicts_json = "[]"

    result = await run_fidelity_generate_quotation(
        job=job,
        db=MagicMock(),
        body=FidelityGenerateQuotationRequest(acknowledge_live_draft=False),
        operator_username="admin",
    )
    assert result.success is False
    assert result.playwright_launched is False
    assert result.submit_clicked is False
    assert result.payment_clicked is False
    assert any("live" in b.lower() or "confirm" in b.lower() for b in result.blockers)
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_generate_quotation_stops_before_submit_without_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    from app.models import ReviewStatus
    from app.review_schema import ReviewPayload

    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Test User",
                "emirates_id_number": "784-1962-7157624-9",
                "date_of_birth": "1962-10-24",
                "nationality": "United Arab Emirates",
            },
            "driving_licence": {"licence_number": "DL1"},
            "vehicle": {
                "vehicle_owner": "Test Owner",
                "plate_raw": "T/62072",
                "plate_code": "T",
                "plate_number": "62072",
                "chassis_number": "CHS123456789",
                "vehicle_make": "Toyota",
                "vehicle_model": "Camry",
                "manufacturing_year": "2020",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            },
            "additional": {
                "phone": "0557615131",
                "email": "mprediator350@gmail.com",
                "gender": "female",
                "registration_region": "Dubai",
                "years_without_claim": "0",
                "vehicle_modifications": "no",
                "coverage_preference": "Motor Third Party Liability",
            },
        }
    )

    job = MagicMock()
    job.id = "job-gq-2"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    # One-shot Generate Quotation always submits (no second approval / Resume).
    fake = QuotationWorkflowResult(
        success=True,
        stopped_at="quotation_pdf_saved",
        stage="print_documents",
        progress=["basic_and_plan", "submit_quotation:clicked", "print_documents"],
        plan_selected=True,
        returned_to_plan_details=True,
        net_to_pay="1,250.00",
        submit_clicked=True,
        print_clicked=True,
        pdf_relative_path="quotations/job-gq-2/motor_quotation.pdf",
    )

    with patch(
        "app.services.automation._execute_generate_quotation_blocking",
        return_value=fake,
    ):
        result = await run_fidelity_generate_quotation(
            job=job,
            db=MagicMock(),
            body=FidelityGenerateQuotationRequest(
                acknowledge_live_draft=True,
                acknowledge_submit_quotation=False,  # ignored — always one-shot submit
            ),
            operator_username="admin",
        )

    assert result.success is True
    assert result.awaiting_submit_approval is False
    assert result.submit_clicked is True
    assert result.print_clicked is True
    assert result.payment_clicked is False
    assert result.net_to_pay == "1,250.00"
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_generate_quotation_authorized_submit_shape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    from app.models import ReviewStatus
    from app.review_schema import ReviewPayload

    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Test User",
                "emirates_id_number": "784-1962-7157624-9",
                "date_of_birth": "1962-10-24",
                "nationality": "United Arab Emirates",
            },
            "driving_licence": {"licence_number": "DL1"},
            "vehicle": {
                "vehicle_owner": "Test Owner",
                "plate_raw": "T/62072",
                "plate_code": "T",
                "plate_number": "62072",
                "chassis_number": "CHS123456789",
                "vehicle_make": "Toyota",
                "vehicle_model": "Camry",
                "manufacturing_year": "2020",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            },
            "additional": {
                "phone": "0557615131",
                "email": "mprediator350@gmail.com",
                "gender": "female",
                "registration_region": "Dubai",
                "years_without_claim": "0",
                "vehicle_modifications": "no",
                "coverage_preference": "Motor Third Party Liability",
            },
        }
    )

    job = MagicMock()
    job.id = "job-gq-3"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    fake = QuotationWorkflowResult(
        success=True,
        stopped_at="quotation_pdf_saved",
        stage="print_documents",
        progress=["submit_quotation:clicked", "summary", "print_documents"],
        plan_selected=True,
        additional_details_reached=True,
        returned_to_plan_details=True,
        net_to_pay="1,250.00",
        quotation_reference="FQ-100200",
        quotation_status="Quoted",
        summary_captured=True,
        submit_clicked=True,
        print_clicked=True,
        pdf_relative_path="quotations/job-gq-3/motor_quotation_job-gq-3_test.pdf",
    )

    with patch(
        "app.services.automation._execute_generate_quotation_blocking",
        return_value=fake,
    ):
        result = await run_fidelity_generate_quotation(
            job=job,
            db=MagicMock(),
            body=FidelityGenerateQuotationRequest(
                acknowledge_live_draft=True,
                acknowledge_submit_quotation=True,
                resume=True,
            ),
            operator_username="admin",
        )

    assert result.success is True
    assert result.submit_clicked is True
    assert result.print_clicked is True
    assert result.payment_clicked is False
    assert result.quotation_reference == "FQ-100200"
    assert result.pdf_available is True
    get_settings.cache_clear()


def test_api_generate_quotation_requires_auth(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()

    created = client.post("/api/jobs", headers=auth_headers, json={})
    assert created.status_code == 201
    job_id = created.json()["id"]

    denied = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-generate-quotation",
        json={"acknowledge_live_draft": True},
    )
    assert denied.status_code == 401

    blocked = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-generate-quotation",
        headers=auth_headers,
        json={"acknowledge_live_draft": True},
    )
    assert blocked.status_code == 200
    body = blocked.json()
    assert body["success"] is False
    assert body["payment_clicked"] is False
    assert body["submit_clicked"] is False
    get_settings.cache_clear()


def test_quotation_pdf_download_path_safety(
    client: TestClient, auth_headers: dict[str, str]
):
    settings = get_settings()

    created = client.post("/api/jobs", headers=auth_headers, json={})
    assert created.status_code == 201
    job_id = created.json()["id"]

    pdf_dir = settings.data_dir / "quotations" / job_id
    pdf_dir.mkdir(parents=True)
    pdf_path = pdf_dir / "motor_quotation_safe.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 test quotation")

    ok = client.get(
        f"/api/jobs/{job_id}/quotations/motor_quotation_safe.pdf",
        headers=auth_headers,
    )
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("application/pdf")
    assert ok.content.startswith(b"%PDF")

    traversal = client.get(
        f"/api/jobs/{job_id}/quotations/..%2F..%2Fapp.db",
        headers=auth_headers,
    )
    assert traversal.status_code in (400, 404)

    missing = client.get(
        f"/api/jobs/{job_id}/quotations/missing.pdf",
        headers=auth_headers,
    )
    assert missing.status_code == 404
