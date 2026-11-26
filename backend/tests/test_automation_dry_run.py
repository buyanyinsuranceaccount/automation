from __future__ import annotations

import io
import sys

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.automation.fidelity_united import FIDELITY_FIELD_MAPPINGS, FidelityUnitedAdapter
from app.automation.registry import get_adapter
from app.automation.schemas import (
    FieldAvailability,
    InsurerId,
    MappingSection,
    MappingVerification,
)
from app.automation.sukoon import SUKOON_FIELD_MAPPINGS, SukoonAdapter
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import DocumentCategory as DC
from app.review_schema import (
    ReviewPayload,
    apply_name_part_suggestions,
    suggest_name_parts,
)


def _png_bytes(color: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    image = Image.new("RGB", (32, 32), color=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _upload(client, headers, job_id, filename, category, content):
    return client.post(
        f"/api/jobs/{job_id}/documents",
        headers=headers,
        files=[
            ("files", (filename, content, "image/png")),
            ("categories", (None, category)),
        ],
    )


def _full_payload(**overrides) -> dict:
    payload = {
        "customer": {
            "name_en": "Sara Ahmed",
            "name_ar": None,
            "emirates_id_number": "784-1111-2222222-3",
            "date_of_birth": "1990-01-15",
            "nationality": "ARE",
            "id_expiry": "2030-01-01",
        },
        "driving_licence": {
            "licence_number": "DL123",
            "licence_issue_date": None,
            "licence_expiry_date": None,
            "licence_place_of_issue": None,
            "licence_issuing_authority": None,
        },
        "vehicle": {
            "plate_number": "12345",
            "plate_code": "A",
            "chassis_number": "CHS123",
            "vehicle_make": "Toyota",
            "vehicle_model": "Camry",
            "manufacturing_year": "2020",
            "registration_date": None,
            "traffic_file_number": None,
        },
        "additional": {
            "phone": "0500000000",
            "email": None,
            "mileage": None,
            "vehicle_value": "85000",
            "accident_history": "None",
            "claims_history": "No claims",
            "coverage_preference": "Motor Third Party Liability",
            "first_name": "Sara",
            "last_name": "Ahmed",
            "name_parts_verified": True,
            "gender": "female",
            "policyholder_type": "individual",
            "registration_region": "Dubai",
            "gcc_specification": "GCC",
            "vehicle_modifications": "None",
            "uae_driving_experience": "5 years",
            "home_country_driving_experience": None,
            "previous_insurance": "None",
            "vehicle_variant": "Camry SE",
        },
    }
    for key, value in overrides.items():
        payload[key] = value
    return payload


@pytest.fixture()
def extracted_job(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    get_settings.cache_clear()

    def fake_extractor(document, images, settings):
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=OptionalText(value="Sara Ahmed"),
                emirates_id_number=OptionalText(value="784-1111-2222222-3"),
                date_of_birth=OptionalText(value="1990-01-15"),
                nationality=OptionalText(value="ARE"),
            )
        if document.category == DC.driving_licence:
            return DocumentVisionExtraction(
                licence_number=OptionalText(value="DL123"),
            )
        if document.category == DC.mulkiya_front:
            return DocumentVisionExtraction(
                plate_number=OptionalText(value="12345"),
                chassis_number=OptionalText(value="CHS123"),
                vehicle_make=OptionalText(value="Toyota"),
                vehicle_model=OptionalText(value="Camry"),
                manufacturing_year=OptionalText(value="2020"),
            )
        return DocumentVisionExtraction()

    monkeypatch.setattr(
        "app.services.extract.default_openai_extractor",
        fake_extractor,
    )

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    for filename, category in [
        ("eid.png", "emirates_id"),
        ("lic.png", "driving_licence"),
        ("mul.png", "mulkiya_front"),
    ]:
        assert (
            _upload(
                client, auth_headers, job_id, filename, category, _png_bytes()
            ).status_code
            == 201
        )

    extracted = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert extracted.status_code == 200, extracted.text
    get_settings.cache_clear()
    return extracted.json()


@pytest.fixture()
def confirmed_job(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": _full_payload(), "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


def test_dry_run_requires_auth(client: TestClient):
    response = client.post("/api/jobs/some-id/automation/dry-run", json={})
    assert response.status_code == 401


def test_dry_run_rejects_unconfirmed_review(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    assert extracted_job["review"]["status"] == "draft"
    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "fidelity_united"},
    )
    assert response.status_code == 400
    assert "not confirmed" in response.json()["detail"].lower()


def test_dry_run_fidelity_confirmed_no_playwright_no_quote(
    client: TestClient,
    auth_headers: dict[str, str],
    confirmed_job: dict,
    monkeypatch: pytest.MonkeyPatch,
):
    execute_calls: list[str] = []

    def fail_execute(*, job_id: str, payload: ReviewPayload):
        execute_calls.append(job_id)
        raise AssertionError("execute_quotation must not run during dry-run")

    monkeypatch.setattr(
        FidelityUnitedAdapter,
        "execute_quotation",
        fail_execute,
    )

    modules_before = set(sys.modules)
    job_id = confirmed_job["id"]
    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "fidelity_united"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["playwright_launched"] is False
    assert body["quotation"] is None
    validation = body["validation"]
    assert validation["insurer"] == "fidelity_united"
    assert validation["review_confirmed"] is True
    assert validation["ready_for_live_automation"] is False
    assert validation["quotation"] is None
    assert validation["browser_automation_implemented"] is False
    assert len(validation["unverified_portal_mappings"]) > 0
    assert any(
        "portal" in b.lower() or "playwright" in b.lower()
        for b in validation["blockers"]
    )
    assert execute_calls == []

    # Response must not leak raw PII fields
    serialized = response.text
    assert "Sara Ahmed" not in serialized
    assert "784-1111-2222222-3" not in serialized
    assert "0500000000" not in serialized

    # Dry-run must not newly load Playwright
    newly_loaded = set(sys.modules) - modules_before
    assert not any(name == "playwright" or name.startswith("playwright.") for name in newly_loaded)


def test_dry_run_reports_missing_required_case_fields(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    incomplete = _full_payload()
    incomplete["additional"]["phone"] = None
    incomplete["additional"]["years_without_claim"] = None
    incomplete["additional"]["claims_history"] = None
    incomplete["additional"]["coverage_preference"] = None

    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": incomplete, "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text

    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "fidelity_united"},
    )
    assert response.status_code == 200
    validation = response.json()["validation"]
    missing_ids = {m["mapping_id"] for m in validation["missing_required"]}
    assert "fu.customer.phone" in missing_ids
    assert "fu.declarations.years_without_claim" in missing_ids
    assert "fu.coverage.selection" in missing_ids
    manual_ids = {m["mapping_id"] for m in validation["manual_input_required"]}
    assert "fu.customer.phone" in manual_ids
    assert validation["ready_for_live_automation"] is False


def test_sukoon_dry_run_still_requires_make_model(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    """Sukoon keeps Make/Model as required_for_live even though shared confirm does not."""
    job_id = extracted_job["id"]
    payload = _full_payload()
    payload["vehicle"]["vehicle_make"] = None
    payload["vehicle"]["vehicle_model"] = None
    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": payload, "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text

    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "sukoon"},
    )
    assert response.status_code == 200
    missing_ids = {
        m["mapping_id"] for m in response.json()["validation"]["missing_required"]
    }
    assert "sk.vehicle.make" in missing_ids
    assert "sk.vehicle.model" in missing_ids


def test_dry_run_sukoon_configured_no_playwright(
    client: TestClient, auth_headers: dict[str, str], confirmed_job: dict
):
    job_id = confirmed_job["id"]
    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "sukoon"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["playwright_launched"] is False
    assert body["quotation"] is None
    validation = body["validation"]
    assert validation["insurer"] == "sukoon"
    assert validation["adapter_configured"] is True
    assert validation["browser_automation_implemented"] is False
    assert validation["ready_for_live_automation"] is False
    assert validation["quotation"] is None
    available_ids = {m["mapping_id"] for m in validation["fields_available"]}
    assert "sk.customer.first_name" in available_ids
    assert "sk.vehicle.chassis_number" in available_ids
    assert any("playwright" in b.lower() for b in validation["blockers"])
    assert any(m["mapping_id"] == "sk.coverage.selection" for m in validation["unverified_portal_mappings"])


def test_dry_run_unsupported_insurer(
    client: TestClient, auth_headers: dict[str, str], confirmed_job: dict
):
    job_id = confirmed_job["id"]
    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        headers=auth_headers,
        json={"insurer": "unknown_carrier"},
    )
    assert response.status_code == 422


def test_fidelity_field_mapping_sections_and_unverified():
    sections = {m.section for m in FIDELITY_FIELD_MAPPINGS}
    assert MappingSection.initial_quotation in sections
    assert MappingSection.customer in sections
    assert MappingSection.driving_licence in sections
    assert MappingSection.vehicle in sections
    assert MappingSection.declarations in sections
    assert MappingSection.coverage in sections
    mapping_ids = {m.mapping_id for m in FIDELITY_FIELD_MAPPINGS}
    assert "fu.customer.name_ar" in mapping_ids
    assert "fu.vehicle.registration_region" in mapping_ids
    assert "fu.documents.supporting" in mapping_ids

    # Coverage TPL selection is verified for MVP; other slots still need portal checks.
    verified_ids = {
        m.mapping_id
        for m in FIDELITY_FIELD_MAPPINGS
        if m.verification == MappingVerification.verified
    }
    assert "fu.coverage.selection" in verified_ids
    for mapping in FIDELITY_FIELD_MAPPINGS:
        if mapping.mapping_id == "fu.coverage.selection":
            continue
        assert mapping.verification == MappingVerification.requires_portal_verification
        # Intent text must not look like a CSS/XPath selector
        assert not mapping.portal_field_intent.startswith("#")
        assert not mapping.portal_field_intent.startswith("//")
        assert "query_selector" not in mapping.portal_field_intent.lower()


def test_fidelity_adapter_validate_unconfirmed_unit():
    adapter = FidelityUnitedAdapter()
    payload = ReviewPayload.model_validate(_full_payload())
    result = adapter.validate_pre_submission(
        job_id="job-test",
        payload=payload,
        review_confirmed=False,
    )
    assert result.review_confirmed is False
    assert result.ready_for_live_automation is False
    assert result.quotation is None
    assert any("not confirmed" in b.lower() for b in result.blockers)


def test_fidelity_execute_not_implemented():
    adapter = FidelityUnitedAdapter()
    payload = ReviewPayload.model_validate(_full_payload())
    with pytest.raises(NotImplementedError):
        adapter.execute_quotation(job_id="job-test", payload=payload)


def test_sukoon_mappings_configured_and_unverified():
    adapter = SukoonAdapter()
    assert adapter.adapter_configured is True
    assert adapter.browser_automation_implemented is False
    mappings = adapter.field_mapping_definitions()
    assert len(mappings) == len(SUKOON_FIELD_MAPPINGS)
    assert mappings
    for mapping in mappings:
        assert mapping.verification == MappingVerification.requires_portal_verification
        assert not mapping.portal_field_intent.startswith("#")
        assert not mapping.portal_field_intent.startswith("//")


def test_registry_returns_known_adapters():
    assert isinstance(get_adapter(InsurerId.fidelity_united), FidelityUnitedAdapter)
    assert isinstance(get_adapter(InsurerId.sukoon), SukoonAdapter)


def test_available_fields_marked_when_values_present():
    adapter = FidelityUnitedAdapter()
    payload = ReviewPayload.model_validate(_full_payload())
    result = adapter.validate_pre_submission(
        job_id="job-test",
        payload=payload,
        review_confirmed=True,
    )
    available_ids = {m.mapping_id for m in result.fields_available}
    assert "fu.customer.name_en" in available_ids
    assert "fu.vehicle.chassis_number" in available_ids
    name_status = next(
        m for m in result.fields_available if m.mapping_id == "fu.customer.name_en"
    )
    assert name_status.value_present is True
    assert name_status.availability == FieldAvailability.available
    # Still not ready — portal mappings unverified + no Playwright
    assert result.ready_for_live_automation is False


def test_suggest_name_parts_not_verified_by_default():
    first, last = suggest_name_parts("Sara Ahmed Ali")
    assert first == "Sara"
    assert last == "Ahmed Ali"
    payload = ReviewPayload.model_validate(
        _full_payload(
            additional={
                "phone": None,
                "email": None,
                "mileage": None,
                "vehicle_value": None,
                "accident_history": None,
                "claims_history": None,
                "coverage_preference": None,
                "first_name": None,
                "last_name": None,
                "name_parts_verified": False,
            }
        )
    )
    payload.customer.name_en = "Sara Ahmed"
    payload.additional.first_name = None
    payload.additional.last_name = None
    apply_name_part_suggestions(payload)
    assert payload.additional.first_name == "Sara"
    assert payload.additional.last_name == "Ahmed"
    assert payload.additional.name_parts_verified is False


def test_sukoon_treats_unverified_name_parts_as_not_ready_for_live():
    adapter = SukoonAdapter()
    payload = ReviewPayload.model_validate(_full_payload())
    payload.additional.name_parts_verified = False
    result = adapter.validate_pre_submission(
        job_id="job-test",
        payload=payload,
        review_confirmed=True,
    )
    assert result.quotation is None
    assert result.ready_for_live_automation is False
    assert any("name_parts_verified" in b for b in result.blockers)
    first = next(
        m for m in result.manual_input_required if m.mapping_id == "sk.customer.first_name"
    )
    assert first.value_present is False
    assert first.availability == FieldAvailability.manual_input_required


def test_shared_confirm_does_not_require_new_additional_fields(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    minimal = _full_payload()
    minimal["additional"] = {
        "phone": "0500000000",
        "email": None,
        "mileage": None,
        "vehicle_value": None,
        "accident_history": "None",
        "claims_history": "None",
        "coverage_preference": "Motor Third Party Liability",
    }
    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": minimal, "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text
    add = confirmed.json()["review"]["payload"]["additional"]
    assert add.get("gender") in (None, "")
    assert add.get("name_parts_verified") is False
