"""Fidelity Plan Details MVP — TPL catalog, gates, safety flags."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.automation.fidelity.plan_catalog import (
    DEFAULT_FIDELITY_PLAN_KEY,
    plan_key_from_coverage_preference,
    resolve_plan_option,
)
from app.automation.fidelity.plan_details_automation import PlanDetailsAutomationResult
from app.automation.schemas import FidelityPlanDetailsRequest
from app.config import get_settings
from app.services.automation import run_fidelity_plan_details


@pytest.fixture(autouse=True)
def _skip_document_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The required-document gate has its own tests (test_required_documents.py)."""
    import app.services.automation as automation_service

    monkeypatch.setattr(automation_service, "require_uploaded_documents", lambda job: None)


def test_default_plan_is_tpl():
    assert DEFAULT_FIDELITY_PLAN_KEY == "tpl"
    plan = resolve_plan_option(None)
    assert plan.key == "tpl"
    assert plan.label == "Motor Third Party Liability"
    assert "Motor Comprehensive" in plan.exclude_labels
    # Bare "Third Party Liability" must NOT be an alias — it appears as cover
    # text inside the Motor Comprehensive card and caused wrong-plan clicks.
    assert "Third Party Liability" not in plan.label_aliases
    assert "TPL" in plan.label_aliases


def test_vehicle_modified_is_not_hard_blocker():
    from app.automation.fidelity.plan_details_discovery import (
        _HARD_PORTAL_BLOCKER_RE,
        is_vehicle_modified_human_gate,
    )
    from app.automation.fidelity import selectors as sel

    msg = "Please correct the following errors: Vehicle Modified Is Mandatory"
    assert is_vehicle_modified_human_gate(msg) is True
    assert _HARD_PORTAL_BLOCKER_RE.search(msg) is None
    assert is_vehicle_modified_human_gate(
        "The chassis number and TCF number already exist in the system."
    ) is False
    # Operator selects Yes/No; bot only reads these radios then clicks Next.
    assert sel.VEHICLE_MODIFIED_NAME == "Vehicle.VehModifiedYn"
    assert 'value="N"' in sel.VEHICLE_MODIFIED_NO_CSS
    assert 'value="Y"' in sel.VEHICLE_MODIFIED_YES_CSS


def test_strip_vehicle_modified_failures_clears_gate_noise():
    from app.automation.fidelity.plan_details_automation import (
        PlanDetailsAutomationResult,
        _strip_vehicle_modified_failures,
    )

    result = PlanDetailsAutomationResult(success=False, stopped_at="test")
    result.errors = [
        "Next blocked by portal alert: Vehicle Modified Is Mandatory",
        "Wizard did not advance to Plan Details after Next (still on Basic Information). "
        "Empty FileUpload fields: Mulkiya Front",
        "Plan option not found",
    ]
    result.blockers = [
        "Vehicle Modified Is Mandatory",
        "Wizard did not advance to Plan Details after Next",
    ]
    _strip_vehicle_modified_failures(result)
    assert result.errors == ["Plan option not found"]
    assert result.blockers == []


def test_coverage_preference_maps_to_tpl_by_default():
    assert plan_key_from_coverage_preference(None) == "tpl"
    assert plan_key_from_coverage_preference("") == "tpl"
    assert plan_key_from_coverage_preference("Motor Third Party Liability") == "tpl"
    assert plan_key_from_coverage_preference("TPL") == "tpl"
    assert plan_key_from_coverage_preference("Motor Comprehensive") == "comprehensive"


def test_unknown_plan_key_raises():
    with pytest.raises(ValueError):
        resolve_plan_option("garage_special")


@pytest.mark.asyncio
async def test_plan_details_requires_acknowledge(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    get_settings.cache_clear()

    job = MagicMock()
    job.id = "job-plan-1"
    job.review = MagicMock()
    job.review.status = MagicMock()
    from app.models import ReviewStatus

    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = "{}"
    job.review.conflicts_json = "[]"

    result = await run_fidelity_plan_details(
        job=job,
        db=MagicMock(),
        body=FidelityPlanDetailsRequest(acknowledge_live_draft=False),
        operator_username="admin",
    )
    assert result.success is False
    assert result.playwright_launched is False
    assert result.plan_selected is False
    assert result.submit_clicked is False
    assert any("acknowledge" in b.lower() for b in result.blockers)
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_plan_details_mocked_success_shape(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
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
    job.id = "job-plan-2"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    fake = PlanDetailsAutomationResult(
        success=True,
        stopped_at="additional_details_captured",
        plan_key="tpl",
        plan_label="Motor Third Party Liability",
        plan_selected=True,
        plan_details_reached=True,
        additional_details_reached=True,
        next_clicked=True,
        net_to_pay="1,250.00",
    )

    with patch(
        "app.services.automation._execute_plan_details_blocking",
        return_value=fake,
    ):
        result = await run_fidelity_plan_details(
            job=job,
            db=MagicMock(),
            body=FidelityPlanDetailsRequest(acknowledge_live_draft=True),
            operator_username="admin",
        )

    assert result.success is True
    assert result.plan_key == "tpl"
    assert result.plan_selected is True
    assert result.comprehensive_selected is False
    assert result.net_to_pay == "1,250.00"
    assert result.submit_clicked is False
    assert result.print_clicked is False
    assert result.payment_clicked is False
    get_settings.cache_clear()


def test_api_plan_details_requires_auth(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()

    created = client.post("/api/jobs", headers=auth_headers, json={})
    assert created.status_code == 201
    job_id = created.json()["id"]

    denied = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-plan-details",
        json={"acknowledge_live_draft": True},
    )
    assert denied.status_code in {401, 403}

    blocked = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-plan-details",
        headers=auth_headers,
        json={"acknowledge_live_draft": False},
    )
    assert blocked.status_code == 200
    body = blocked.json()
    assert body["success"] is False
    assert body["plan_selected"] is False
    assert body["submit_clicked"] is False
    get_settings.cache_clear()
