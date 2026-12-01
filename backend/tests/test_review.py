from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import DocumentCategory as DC
from app.review_schema import (
    AdditionalInsuranceInfo,
    ReviewPayload,
    validate_shared_schema,
)
from app.extraction_schema import (
    CustomerFieldsOut,
    DrivingLicenceFieldsOut,
    VehicleFieldsOut,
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
            "email": "ops@example.test",
            "years_without_claim": "2",
            "vehicle_modifications": "no",
            "mileage": None,
            "vehicle_value": None,
            "accident_history": None,
            "claims_history": None,
            "coverage_preference": None,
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


def test_validate_shared_schema_missing_fields():
    payload = ReviewPayload(
        customer=CustomerFieldsOut(name_en="A"),
        driving_licence=DrivingLicenceFieldsOut(),
        vehicle=VehicleFieldsOut(),
        additional=AdditionalInsuranceInfo(),
    )
    missing = validate_shared_schema(payload)
    assert "emirates_id_number" in missing
    assert "plate_number" in missing
    # Make/Model are portal-autofill / insurer-specific — not shared-required
    assert "vehicle_make" not in missing
    assert "vehicle_model" not in missing


def test_confirm_allows_missing_make_model_when_other_shared_present():
    from app.review_schema import SHARED_REQUIRED_FIELDS

    assert "vehicle_make" not in SHARED_REQUIRED_FIELDS
    assert "vehicle_model" not in SHARED_REQUIRED_FIELDS
    payload = ReviewPayload(
        customer=CustomerFieldsOut(
            name_en="Sara Ahmed",
            emirates_id_number="784-1",
            date_of_birth="1990-01-01",
            nationality="ARE",
        ),
        driving_licence=DrivingLicenceFieldsOut(licence_number="DL1"),
        vehicle=VehicleFieldsOut(
            plate_number="62072",
            chassis_number="CHS1",
            manufacturing_year="2020",
            vehicle_make=None,
            vehicle_model=None,
        ),
        additional=AdditionalInsuranceInfo(
            phone="0500000000",
            email="ops@example.test",
            years_without_claim="2",
            vehicle_modifications="no",
        ),
    )
    assert validate_shared_schema(payload) == []


def test_save_incomplete_draft(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    incomplete = _full_payload()
    incomplete["customer"]["name_en"] = None

    response = client.put(
        f"/api/jobs/{job_id}/review",
        headers=auth_headers,
        json={"payload": incomplete, "acknowledged_fields": []},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["review"]["status"] == "draft"
    assert body["review"]["payload"]["customer"]["name_en"] is None
    assert body["review"]["confirmed_at"] is None


def test_confirm_requires_shared_fields(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    incomplete = _full_payload()
    incomplete["vehicle"]["chassis_number"] = None

    response = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": incomplete, "acknowledged_fields": []},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["missing_fields"] == ["chassis_number"]


def test_confirm_without_make_model(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    payload = _full_payload()
    payload["vehicle"]["vehicle_make"] = None
    payload["vehicle"]["vehicle_model"] = None

    response = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": payload, "acknowledged_fields": []},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["review"]["status"] == "confirmed"
    assert body["review"]["payload"]["vehicle"]["vehicle_make"] is None
    assert body["review"]["payload"]["vehicle"]["vehicle_model"] is None


def test_confirm_and_persist_manual_correction(
    client: TestClient, auth_headers: dict[str, str], extracted_job: dict
):
    job_id = extracted_job["id"]
    payload = _full_payload()
    payload["customer"]["name_en"] = "Sara A. Corrected"
    payload["additional"]["coverage_preference"] = "comprehensive"

    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": payload, "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["review"]["status"] == "confirmed"
    assert body["review"]["payload"]["customer"]["name_en"] == "Sara A. Corrected"
    assert (
        body["review"]["payload"]["additional"]["coverage_preference"]
        == "comprehensive"
    )

    fetched = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert fetched["review"]["status"] == "confirmed"
    assert fetched["review"]["payload"]["customer"]["name_en"] == "Sara A. Corrected"


def test_reextract_preserves_manual_and_requires_conflict_ack(
    client: TestClient,
    auth_headers: dict[str, str],
    extracted_job: dict,
    monkeypatch: pytest.MonkeyPatch,
):
    from app.config import get_settings

    job_id = extracted_job["id"]
    payload = _full_payload()
    payload["customer"]["name_en"] = "Manual Name"
    assert (
        client.put(
            f"/api/jobs/{job_id}/review",
            headers=auth_headers,
            json={"payload": payload, "acknowledged_fields": []},
        ).status_code
        == 200
    )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    get_settings.cache_clear()

    def fake_extractor(document, images, settings):
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=OptionalText(value="New Extracted Name"),
                emirates_id_number=OptionalText(value="784-1111-2222222-3"),
                date_of_birth=OptionalText(value="1990-01-15"),
                nationality=OptionalText(value="ARE"),
            )
        if document.category == DC.driving_licence:
            return DocumentVisionExtraction(licence_number=OptionalText(value="DL123"))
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

    reextracted = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert reextracted.status_code == 200, reextracted.text
    body = reextracted.json()
    assert body["review"]["payload"]["customer"]["name_en"] == "Manual Name"
    assert body["review"]["status"] == "draft"
    assert any(c["field"] == "name_en" for c in body["review"]["conflicts"])

    blocked = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={
            "payload": body["review"]["payload"],
            "acknowledged_fields": [],
        },
    )
    assert blocked.status_code == 400
    assert "name_en" in blocked.json()["detail"]["unresolved_conflicts"]

    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={
            "payload": body["review"]["payload"],
            "acknowledged_fields": ["name_en"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["review"]["status"] == "confirmed"
    get_settings.cache_clear()
