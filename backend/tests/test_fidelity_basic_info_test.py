"""Fidelity Basic Information test — gates, case prep, mocked runner (no live portal)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.automation.fidelity.case_prep import (
    emirates_id_mask_payload,
    is_dubai_place,
    normalize_emirates_id,
    normalize_gender_label,
    normalize_ncd_option,
    normalize_place_step1,
    normalize_portal_dob,
    prepare_basic_info_case_values,
)
from app.automation.browser.errors import PortalAutomationError
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _contact_fields_validation_snapshot,
    _contact_value_matches,
    _dismiss_premature_invalid_emirates_id,
    _is_duplicate_chassis_tcf_message,
    _open_motor_new_quotation,
    _sync_duplicate_contact_fields,
)
from app.automation.fidelity import selectors as fidelity_sel
from app.automation.schemas import FidelityBasicInfoTestRequest
from app.config import get_settings
from app.review_schema import ReviewPayload
from app.services.automation import run_fidelity_basic_info_test


@pytest.fixture(autouse=True)
def _skip_document_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The required-document gate has its own tests (test_required_documents.py)."""
    import app.services.automation as automation_service

    monkeypatch.setattr(automation_service, "require_uploaded_documents", lambda job: None)


def _payload(**overrides) -> ReviewPayload:
    data = {
        "customer": {
            "name_en": "Sara Ahmed",
            "emirates_id_number": "784-1962-7157624-9",
            "date_of_birth": "1962-10-24",
            "nationality": "United Arab Emirates",
        },
        "driving_licence": {"licence_number": "DL123"},
        "vehicle": {
            "vehicle_owner": "Sara Owner",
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
            "phone": "0501234567",
            "email": "sara@example.com",
            "gender": "female",
            "registration_region": "Dubai",
            "years_without_claim": "2",
            "vehicle_modifications": "no",
            "coverage_preference": "Motor Third Party Liability",
        },
    }
    for key, value in overrides.items():
        data[key] = value
    return ReviewPayload.model_validate(data)


def test_normalize_helpers():
    assert normalize_portal_dob("1962-10-24") == "24/10/1962"
    assert normalize_gender_label("female") == "Female"
    assert normalize_gender_label("M") == "Male"
    assert normalize_ncd_option("2") == "2 Years"
    assert normalize_ncd_option("1 Year") == "1 Year"
    assert normalize_ncd_option("0") == "0 Year"
    assert normalize_emirates_id("784196271576249") == "784-1962-7157624-9"
    assert normalize_emirates_id("784-1962-7157624-9") == "784-1962-7157624-9"
    # Mask already has 784- — automation must type only the trailing 12.
    assert emirates_id_mask_payload("784196271576249") == "196271576249"
    assert emirates_id_mask_payload("784196271576249") != "784196271576249"
    assert normalize_place_step1("دبي") == "DUBAI"
    assert normalize_place_step1("Dubai") == "DUBAI"
    assert is_dubai_place("دبي") is True
    assert is_dubai_place("Dubai") is True


@pytest.mark.asyncio
async def test_open_motor_new_quotation_retries_then_clear_error():
    from unittest.mock import AsyncMock, MagicMock

    page = MagicMock()
    motor = MagicMock()
    motor.wait_for = AsyncMock()
    motor.click = AsyncMock()
    page.locator = MagicMock(return_value=MagicMock(first=motor))
    page.wait_for_timeout = AsyncMock()

    quote = MagicMock()
    quote.is_visible = AsyncMock(return_value=False)  # submenu closed
    quote.wait_for = AsyncMock(side_effect=TimeoutError("not visible"))
    quote.click = AsyncMock()

    async def fake_locator(_page):
        return quote

    with patch(
        "app.automation.fidelity.basic_info_test._new_quotation_locator",
        side_effect=fake_locator,
    ):
        with pytest.raises(PortalAutomationError) as exc:
            await _open_motor_new_quotation(page)

    assert exc.value.stage == "nav_new_quotation"
    assert "new_quotation" in str(exc.value).lower()
    assert motor.click.await_count == 2  # closed both times: Motor opened each attempt


@pytest.mark.asyncio
async def test_premature_invalid_emirates_id_dismissed_when_mask_complete(
    monkeypatch: pytest.MonkeyPatch,
):
    """Portal may flash Invalid EID while the mask already holds 15 correct digits."""
    from unittest.mock import AsyncMock

    expected = "784196271576249"
    result = BasicInfoTestRunResult(success=False, stopped_at="test")
    page = MagicMock()

    monkeypatch.setattr(
        "app.automation.fidelity.basic_info_test._handle_step1_validation_modal",
        AsyncMock(side_effect=["Invalid Emirates ID.", None]),
    )
    monkeypatch.setattr(
        "app.automation.fidelity.basic_info_test._eid_matches_expected",
        AsyncMock(return_value=True),
    )
    loc = MagicMock()
    loc.focus = AsyncMock()
    loc.press = AsyncMock()
    page.locator = MagicMock(return_value=loc)
    page.wait_for_timeout = AsyncMock()

    msg = await _dismiss_premature_invalid_emirates_id(
        page, result, expected, context="after_fill"
    )
    assert msg is None
    assert any(
        f.detail and "premature_invalid_dismissed" in f.detail
        for f in result.field_results
    )
    assert result.errors == []


@pytest.mark.asyncio
async def test_real_invalid_emirates_id_still_blocks(
    monkeypatch: pytest.MonkeyPatch,
):
    from unittest.mock import AsyncMock

    result = BasicInfoTestRunResult(success=False, stopped_at="test")
    page = MagicMock()
    monkeypatch.setattr(
        "app.automation.fidelity.basic_info_test._handle_step1_validation_modal",
        AsyncMock(return_value="Invalid Emirates ID."),
    )
    monkeypatch.setattr(
        "app.automation.fidelity.basic_info_test._eid_matches_expected",
        AsyncMock(return_value=False),
    )

    msg = await _dismiss_premature_invalid_emirates_id(
        page, result, "784196271576249", context="after_fill"
    )
    assert msg == "Invalid Emirates ID."
    assert result.errors == []  # caller records the hard error


def test_prepare_case_values_from_confirmed_payload():
    values = prepare_basic_info_case_values(_payload())
    assert values.missing_required == []
    assert values.place_step1 == "DUBAI"
    assert values.place_basic == "Dubai"
    assert values.plate_code == "T"
    assert values.plate_number == "62072"
    assert values.date_of_birth == "24/10/1962"
    assert values.gender_label == "Female"
    assert values.years_without_claim_option == "2 Years"
    assert values.needs_dubai_tcf is True
    assert values.assured_name == "Sara Owner"
    assert values.vehicle_make == "Toyota"
    assert values.vehicle_model == "Camry"
    # Make/Model are OCR fallbacks — not blocking case prep
    assert "vehicle_make" not in values.missing_required
    assert "vehicle_model" not in values.missing_required


def test_prepare_case_values_allows_empty_make_model():
    values = prepare_basic_info_case_values(
        _payload(
            vehicle={
                "vehicle_owner": "Sara Owner",
                "plate_raw": "T/62072",
                "plate_code": "T",
                "plate_number": "62072",
                "chassis_number": "CHS123456789",
                "vehicle_make": None,
                "vehicle_model": None,
                "manufacturing_year": "2020",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            }
        )
    )
    assert values.vehicle_make is None
    assert values.vehicle_model is None
    assert values.missing_required == []


def test_prepare_case_values_splits_plate_raw_when_parts_missing():
    values = prepare_basic_info_case_values(
        _payload(
            vehicle={
                "vehicle_owner": "Owner",
                "plate_raw": "T/62072",
                "plate_code": None,
                "plate_number": None,
                "chassis_number": "CHS1",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            }
        )
    )
    assert values.plate_code == "T"
    assert values.plate_number == "62072"
    assert "plate_code" not in values.missing_required


def test_prepare_case_values_reports_missing_required():
    values = prepare_basic_info_case_values(
        _payload(
            additional={
                "phone": None,
                "email": None,
                "gender": None,
                "registration_region": "Dubai",
                "years_without_claim": None,
            }
        )
    )
    assert "mobile" in values.missing_required
    assert "email" in values.missing_required
    assert "gender" in values.missing_required
    assert "years_without_claim" in values.missing_required


@pytest.mark.asyncio
async def test_service_blocks_without_acknowledge(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    get_settings.cache_clear()

    job = MagicMock()
    job.id = "job-1"
    job.review = None

    result = await run_fidelity_basic_info_test(
        job=job,
        db=MagicMock(),
        body=FidelityBasicInfoTestRequest(acknowledge_live_draft=False),
        operator_username="admin",
    )
    assert result.success is False
    assert result.playwright_launched is False
    assert any("acknowledge" in b.lower() for b in result.blockers)
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_service_blocks_when_live_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    get_settings.cache_clear()

    payload = _payload()
    job = MagicMock()
    job.id = "job-1"
    job.review = MagicMock()
    job.review.status = MagicMock(value="confirmed")
    from app.models import ReviewStatus

    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    result = await run_fidelity_basic_info_test(
        job=job,
        db=MagicMock(),
        body=FidelityBasicInfoTestRequest(acknowledge_live_draft=True),
        operator_username="admin",
    )
    assert result.success is False
    assert result.playwright_launched is False
    assert any("LIVE_ENABLED" in b for b in result.blockers)
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_service_runs_mocked_portal_fill(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    get_settings.cache_clear()

    payload = _payload()
    from app.models import ReviewStatus

    job = MagicMock()
    job.id = "job-1"
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"

    fake_result = BasicInfoTestRunResult(
        success=True,
        stopped_at="basic_information_filled_before_next",
        playwright_launched=True,
        mulem_error_seen=True,
        mulem_dismissed=True,
        proceeded_to_quote=True,
        basic_info_reached=True,
        portal_url="https://insure.fidelityunited.ae/",
    )
    fake_result.field_results = []
    fake_result.chassis_autofill_observed = {"make": False, "model": False, "year": False}

    with patch(
        "app.services.automation._execute_basic_info_blocking",
        return_value=fake_result,
    ):
        result = await run_fidelity_basic_info_test(
            job=job,
            db=MagicMock(),
            body=FidelityBasicInfoTestRequest(acknowledge_live_draft=True),
            operator_username="admin",
        )

    assert result.success is True
    assert result.playwright_launched is True
    assert result.mulem_error_seen is True
    assert result.next_clicked is False
    assert result.submit_clicked is False
    assert result.print_clicked is False
    assert result.payment_clicked is False
    assert "Sara" not in result.model_dump_json()
    assert "784-1962" not in result.model_dump_json()
    assert "0501234567" not in result.model_dump_json()
    get_settings.cache_clear()


def test_api_endpoint_requires_auth_and_acknowledge(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()

    created = client.post("/api/jobs", headers=auth_headers, json={})
    assert created.status_code == 201
    job_id = created.json()["id"]

    denied = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-basic-info-test",
        json={"acknowledge_live_draft": True},
    )
    assert denied.status_code in {401, 403}

    blocked = client.post(
        f"/api/jobs/{job_id}/automation/fidelity-basic-info-test",
        headers=auth_headers,
        json={"acknowledge_live_draft": False},
    )
    assert blocked.status_code == 200
    body = blocked.json()
    assert body["success"] is False
    assert body["playwright_launched"] is False
    assert body["next_clicked"] is False
    assert any("acknowledge" in b.lower() for b in body["blockers"])
    get_settings.cache_clear()


def test_contact_duplicate_selectors_are_distinct_from_primary():
    """Portal keeps zero-size name= twins that must be synced separately."""
    assert fidelity_sel.MOBILE == "#PolAssrMob"
    assert fidelity_sel.EMAIL == "#PolAssrMail"
    assert fidelity_sel.MOBILE_NAME_DUP == "#EmailPolAssrMobile"
    assert fidelity_sel.EMAIL_NAME_DUP == "#EmailPolAssrEmail"
    assert fidelity_sel.MOBILE != fidelity_sel.MOBILE_NAME_DUP
    assert fidelity_sel.EMAIL != fidelity_sel.EMAIL_NAME_DUP


def test_contact_fields_validation_snapshot_detects_empty_dups_and_stale_invalid():
    """Regression: visible fill + empty name-dups → mandatory Next alerts."""
    after_fill_like = {
        "mobile": {"present": True, "valueLen": 10},
        "email": {"present": True, "valueLen": 23},
        "mobile_dup": {"present": True, "valueLen": 0},
        "email_dup": {"present": True, "valueLen": 0},
        "invalid_keys": [
            "Policy.PolAssrMobile",
            "Policy.PolAssrEmail",
            "Policy.PolAssrName",
        ],
    }
    snap = _contact_fields_validation_snapshot(after_fill_like)
    assert snap["primary_mobile_len"] == 10
    assert snap["primary_email_len"] == 23
    assert snap["dup_mobile_len"] == 0
    assert snap["dup_email_len"] == 0
    assert snap["mobile_still_invalid"] is True
    assert snap["email_still_invalid"] is True

    after_sync_like = {
        "mobile": {"present": True, "valueLen": 10},
        "email": {"present": True, "valueLen": 23},
        "mobile_dup": {"present": True, "valueLen": 10},
        "email_dup": {"present": True, "valueLen": 23},
        "invalid_keys": ["Policy.PolAssrName"],
    }
    snap2 = _contact_fields_validation_snapshot(after_sync_like)
    assert snap2["dup_mobile_len"] == 10
    assert snap2["dup_email_len"] == 23
    assert snap2["mobile_still_invalid"] is False
    assert snap2["email_still_invalid"] is False


@pytest.mark.asyncio
async def test_sync_duplicate_contact_fields_passes_selectors_and_values():
    """Ensure sync targets both primary and zero-size name duplicates."""
    calls: list[tuple] = []

    class FakePage:
        async def evaluate(self, script, arg=None):
            calls.append((script, arg))
            return {
                "mobile": {"present": True, "valueLen": len(arg["mobile"])},
                "email": {"present": True, "valueLen": len(arg["email"])},
                "mobile_dup": {"present": True, "valueLen": len(arg["mobile"])},
                "email_dup": {"present": True, "valueLen": len(arg["email"])},
                "invalid_keys": [],
                "same_name_mobile_count": 2,
                "same_name_email_count": 2,
            }

    out = await _sync_duplicate_contact_fields(
        FakePage(),
        mobile="0557615131",
        email="mprediator350@gmail.com",
    )
    assert out["invalid_keys"] == []
    assert out["same_name_mobile_count"] == 2
    assert len(calls) == 1
    _script, arg = calls[0]
    assert arg["mobSel"] == fidelity_sel.MOBILE
    assert arg["mailSel"] == fidelity_sel.EMAIL
    assert arg["mobDup"] == fidelity_sel.MOBILE_NAME_DUP
    assert arg["mailDup"] == fidelity_sel.EMAIL_NAME_DUP
    assert arg["mobile"] == "0557615131"
    assert arg["email"] == "mprediator350@gmail.com"
    assert "Policy.PolAssrMobile" in _script
    assert "EmailPolAssrMobile" in _script or arg["mobDup"] == "#EmailPolAssrMobile"


@pytest.mark.asyncio
async def test_record_contact_dup_sync_stages_on_result():
    from app.automation.fidelity.basic_info_test import _record_contact_dup_sync

    class FakePage:
        async def evaluate(self, script, arg=None):
            return {
                "mobile": {"present": True, "valueLen": 10},
                "email": {"present": True, "valueLen": 23},
                "mobile_dup": {"present": True, "valueLen": 10},
                "email_dup": {"present": True, "valueLen": 23},
                "invalid_keys": [],
            }

    result = BasicInfoTestRunResult(success=False, stopped_at="test")
    await _record_contact_dup_sync(
        FakePage(),
        result,
        mobile="0557615131",
        email="mprediator350@gmail.com",
        stage="before_next",
    )
    ids = [f.field_id for f in result.field_results]
    assert "basic.contact_dup_sync_before_next" in ids
    assert result.errors == []


def test_contact_value_matches_accepts_digits_and_exact():
    assert _contact_value_matches("0557615131", "0557615131")
    assert _contact_value_matches("055-761-5131", "0557615131")
    assert not _contact_value_matches("", "0557615131")
    assert not _contact_value_matches("Example:05/971xxxxxxx", "0557615131")
    assert _contact_value_matches(
        "mprediator350@gmail.com", "mprediator350@gmail.com"
    )


@pytest.mark.asyncio
async def test_select_by_label_handles_disabled_select2():
    """Disabled Select2 native <select> must not hang; JS set should succeed."""
    from app.automation.fidelity.basic_info_test import _select_by_label

    class FakeLocator:
        def __init__(self):
            self._calls = []

        async def wait_for(self, **kwargs):
            return None

        async def evaluate(self, script, arg=None):
            self._calls.append((script, arg))
            if "disabled:" in script or "selectedText" in script:
                return {
                    "disabled": True,
                    "value": "",
                    "selectedText": "",
                    "options": [
                        {"text": "-- Select --", "value": ""},
                        {"text": "United Arab Emirates", "value": "AE"},
                    ],
                }
            # JS set path
            return True

    class FakePage:
        def locator(self, css):
            loc = FakeLocator()
            loc.first = loc
            self.last = loc
            return loc

    page = FakePage()
    ok = await _select_by_label(page, "#PolAssrNation", "United Arab Emirates")
    assert ok is True
    assert any("wasDisabled" in (c[0] or "") for c in page.last._calls)


@pytest.mark.asyncio
async def test_fill_skips_readonly_when_already_set():
    """Readonly Assured Name must not hang on Playwright fill()."""
    from app.automation.fidelity.basic_info_test import _fill

    class FakeLocator:
        def __init__(self):
            self.fill_calls = 0

        @property
        def first(self):
            return self

        async def wait_for(self, **kwargs):
            return None

        async def evaluate(self, script, arg=None):
            if "readOnly" in script:
                return {
                    "value": "AYOUB ALI SALEH",
                    "disabled": False,
                    "readOnly": True,
                }
            raise AssertionError("should not JS-set when value already matches")

        async def click(self, **kwargs):
            raise AssertionError("should not click readonly matched field")

        async def fill(self, *args, **kwargs):
            self.fill_calls += 1
            raise AssertionError("should not fill readonly matched field")

    class FakePage:
        def locator(self, css):
            return FakeLocator()

    await _fill(FakePage(), "#assrnameinput", "AYOUB ALI SALEH")


def test_duplicate_chassis_tcf_message_detected():
    msg = (
        "The chassis number and TCF number already exist in the system. "
        "Please contact the Insurance company directly."
    )
    assert _is_duplicate_chassis_tcf_message(msg) is True
    assert _is_duplicate_chassis_tcf_message("Mobile Number is mandatory") is False
