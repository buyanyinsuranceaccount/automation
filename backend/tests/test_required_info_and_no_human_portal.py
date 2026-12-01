"""Required operator information per flow, and a portal run that never waits for a person."""

import asyncio

from app.automation.fidelity import plan_details_automation as pda
from app.automation.fidelity import plan_details_discovery as pdd
from app.automation.fidelity import selectors as sel
from app.automation.fidelity.case_prep import prepare_basic_info_case_values
from app.automation.fidelity.plan_details_automation import PlanDetailsAutomationResult
from app.automation.fidelity.plan_details_discovery import PlanDetailsDiscoveryResult
from app.models import InsuranceType
from app.review_schema import (
    REQUIRED_ADDITIONAL_FIELDS,
    REQUIRED_ADDITIONAL_FIELDS_VCC,
    ReviewPayload,
    validate_shared_schema,
)

RENEWAL_REQUIRED = {"phone", "email", "years_without_claim", "vehicle_modifications"}
VCC_REQUIRED = {
    "phone",
    "email",
    "first_registration_date",
    "has_valid_insurance",
    "previous_policy_type",
    "years_without_claim",
    "vehicle_modifications",
}


def _payload(**additional) -> ReviewPayload:
    return ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "A B",
                "emirates_id_number": "784-1989-5393092-6",
                "date_of_birth": "1989-01-19",
                "nationality": "India",
            },
            "driving_licence": {"licence_number": "123"},
            "vehicle": {
                "plate_number": "1",
                "chassis_number": "ZFF90HMJ000245840",
                "manufacturing_year": "2020",
            },
            "vcc": {
                "vcc_card_number": "330299",
                "vcc_declaration_date": "2026-11-18",
                "vcc_customs_center": "Dubai Customs",
            },
            "additional": additional,
        }
    )


# --------------------------------------------------------------- required lists


def test_required_lists_match_the_agreed_fields():
    assert set(REQUIRED_ADDITIONAL_FIELDS) == RENEWAL_REQUIRED
    assert set(REQUIRED_ADDITIONAL_FIELDS_VCC) == VCC_REQUIRED


def test_renewal_reports_each_missing_required_field():
    missing = validate_shared_schema(_payload(), InsuranceType.renewal)
    assert RENEWAL_REQUIRED <= set(missing)


def test_renewal_is_complete_with_only_the_required_fields():
    payload = _payload(
        phone="0500000000",
        email="a@b.test",
        years_without_claim="2",
        vehicle_modifications="no",
    )
    assert validate_shared_schema(payload, InsuranceType.renewal) == []


def test_optional_fields_never_block_confirmation():
    payload = _payload(
        phone="0500000000",
        email="a@b.test",
        years_without_claim="2",
        vehicle_modifications="yes",
        mileage=None,
        vehicle_value=None,
        gcc_specification=None,
    )
    assert validate_shared_schema(payload, InsuranceType.renewal) == []


def test_vehicle_modified_must_be_an_explicit_yes_or_no():
    payload = _payload(
        phone="0500000000",
        email="a@b.test",
        years_without_claim="2",
        vehicle_modifications="None",
    )
    assert "vehicle_modifications" in validate_shared_schema(payload, InsuranceType.renewal)


def test_vcc_requires_its_own_fields_and_emirates_to_register():
    missing = set(validate_shared_schema(_payload(), InsuranceType.buy_vcc))
    assert VCC_REQUIRED <= missing
    assert "emirates_to_register" in missing


def test_vcc_complete_when_all_required_fields_are_set():
    payload = _payload(
        phone="0500000000",
        email="a@b.test",
        years_without_claim="1",
        vehicle_modifications="no",
        first_registration_date="01/01/2026",
        has_valid_insurance="no",
        previous_policy_type="Motor Comprehensive",
        registration_region="Dubai",
    )
    assert validate_shared_schema(payload, InsuranceType.buy_vcc) == []


def test_portal_case_prep_blocks_before_browser_when_vehicle_modified_missing():
    payload = _payload(
        phone="0500000000",
        email="a@b.test",
        years_without_claim="2",
        gender="male",
        registration_region="Dubai",
    )
    payload.vehicle.plate_code = "T"
    values = prepare_basic_info_case_values(payload)
    assert "vehicle_modified" in values.missing_required


# ----------------------------------------------------------- no waiting in portal


class _FakeLocator:
    def __init__(self, page, css):
        self.page, self.css = page, css

    @property
    def first(self):
        return self

    async def check(self, timeout=None):
        self.page.checked.append(self.css)

    async def count(self):
        return 1

    async def inner_text(self):
        return "Next"

    async def scroll_into_view_if_needed(self):
        return None

    async def click(self, **_):
        self.page.clicked += 1

    def filter(self, **_):
        return self


class _FakePage:
    def __init__(self):
        self.checked, self.clicked, self.waited = [], 0, 0

    def locator(self, css):
        return _FakeLocator(self, css)

    def get_by_role(self, *_a, **_k):
        return _FakeLocator(self, "role")

    async def wait_for_timeout(self, _ms):
        self.waited += 1


def _patch_vm(monkeypatch):
    state = {"next_clicked": False}

    async def active(page):
        return state["next_clicked"]

    async def next_once(page, proxy):
        state["next_clicked"] = True
        proxy.next_clicked = True
        return True

    async def no_modal(page):
        return False

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(pda, "_plan_details_step_active", active)
    monkeypatch.setattr(pda, "_click_wizard_next_once", next_once)
    monkeypatch.setattr(pda, "_modal_or_error_visible", no_modal)
    monkeypatch.setattr(pda, "_scroll_vehicle_modified_into_view", noop)
    return state


def test_vehicle_modified_without_saved_choice_stops_without_waiting(monkeypatch):
    _patch_vm(monkeypatch)
    page = _FakePage()
    result = PlanDetailsAutomationResult(success=False, stopped_at="start")
    ok = asyncio.run(pda._resolve_vehicle_modified_and_advance(page, result, choice=None))
    assert ok is False
    assert page.waited == 0  # never polls or waits for a person
    assert any("Vehicle Modified is required" in e for e in result.errors)
    assert "vehicle_modified_required" in result.blockers


def test_saved_no_is_applied_and_run_continues_without_waiting(monkeypatch):
    _patch_vm(monkeypatch)
    page = _FakePage()
    result = PlanDetailsAutomationResult(success=False, stopped_at="start")
    ok = asyncio.run(pda._resolve_vehicle_modified_and_advance(page, result, choice="N"))
    assert ok is True
    assert page.checked == [sel.VEHICLE_MODIFIED_NO_CSS]
    assert result.plan_details_reached is True
    assert result.human_action_required is None
    assert any("applied from the review form" in w for w in result.warnings)


def test_saved_yes_selects_the_yes_radio(monkeypatch):
    _patch_vm(monkeypatch)
    page = _FakePage()
    result = PlanDetailsAutomationResult(success=False, stopped_at="start")
    assert asyncio.run(pda._resolve_vehicle_modified_and_advance(page, result, choice="Y")) is True
    assert page.checked == [sel.VEHICLE_MODIFIED_YES_CSS]


def test_age_over_15_popup_is_closed_and_the_run_continues(monkeypatch):
    seen = {"modal": 0, "dismissed": 0}
    popup = "Warning: Only Tpl is applicable for Vehicle Age greater than 15"

    async def modal_visible(page):
        seen["modal"] += 1
        return seen["modal"] == 2  # appears once, right after Next

    async def read_msg(page):
        return popup

    async def dismiss(page, **_):
        seen["dismissed"] += 1
        return ["ok"]

    async def busy(page):
        return False

    async def idle(page, **_):
        return {"busy": False, "advanced": True}

    async def plan_active(page):
        return True

    monkeypatch.setattr(pdd, "_modal_or_error_visible", modal_visible)
    monkeypatch.setattr(pdd, "_read_swal_message", read_msg)
    monkeypatch.setattr(pdd, "_pause_then_dismiss_ok", dismiss)
    monkeypatch.setattr(pdd, "_portal_busy_overlay_visible", busy)
    monkeypatch.setattr(pdd, "_wait_for_portal_idle_or_plan_details", idle)
    monkeypatch.setattr(pdd, "_plan_details_step_active", plan_active)

    result = PlanDetailsDiscoveryResult(success=False, stopped_at="start")
    ok = asyncio.run(pdd._click_wizard_next_once(_FakePage(), result))
    assert ok is True
    assert seen["dismissed"] >= 1  # OK clicked on the popup
    assert result.human_gates == []  # no approval step
    assert result.errors == []
    assert any("acknowledged automatically" in w for w in result.warnings)


def _run_next_with_popup(monkeypatch, popup, modal_calls_true):
    seen = {"calls": 0, "dismissed": 0}

    async def modal_visible(page):
        seen["calls"] += 1
        return seen["calls"] in modal_calls_true

    async def read_msg(page):
        return popup

    async def dismiss(page, **_):
        seen["dismissed"] += 1
        return ["ok"]

    async def busy(page):
        return False

    async def idle(page, **_):
        return {"busy": False, "advanced": True}

    async def plan_active(page):
        return True

    monkeypatch.setattr(pdd, "_modal_or_error_visible", modal_visible)
    monkeypatch.setattr(pdd, "_read_swal_message", read_msg)
    monkeypatch.setattr(pdd, "_pause_then_dismiss_ok", dismiss)
    monkeypatch.setattr(pdd, "_portal_busy_overlay_visible", busy)
    monkeypatch.setattr(pdd, "_wait_for_portal_idle_or_plan_details", idle)
    monkeypatch.setattr(pdd, "_plan_details_step_active", plan_active)
    result = PlanDetailsDiscoveryResult(success=False, stopped_at="start")
    ok = asyncio.run(pdd._click_wizard_next_once(_FakePage(), result))
    return ok, result, seen


def test_edata_vehicle_value_popup_after_next_is_closed_and_run_continues(monkeypatch):
    ok, result, seen = _run_next_with_popup(
        monkeypatch, "Unable to Fetch Vehicle Value From E-Data", {2}
    )
    assert ok is True
    assert seen["dismissed"] >= 1
    assert result.errors == []
    assert result.basic_info_blockers == []
    assert result.human_gates == []


def test_edata_popup_before_next_is_closed_and_run_continues(monkeypatch):
    ok, result, seen = _run_next_with_popup(
        monkeypatch, "Unable to Fetch Vehicle Value From E-Data", {1}
    )
    assert ok is True
    assert result.errors == []


def test_real_portal_blockers_still_stop_the_run(monkeypatch):
    ok, result, _ = _run_next_with_popup(
        monkeypatch, "Chassis number and TCF number already exist in the system", {2}
    )
    assert ok is False
    assert result.errors
