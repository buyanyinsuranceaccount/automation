"""P0 critical OCR source-conflict handling and unified Mulkiya category."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.review_schema import (
    ReviewPayload,
    build_review_conflicts,
    unresolved_conflict_fields,
)
from app.services.extract import merge_document_extracted


def _png_bytes(color: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    image = Image.new("RGB", (32, 32), color=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _doc(doc_id: str, category: DocumentCategory) -> Document:
    return Document(
        id=doc_id,
        job_id="job-1",
        category=category,
        original_filename=f"{doc_id}.png",
        stored_filename=f"{doc_id}.png",
        relative_path=f"uploads/job-1/{doc_id}.png",
        content_type="image/png",
        size_bytes=10,
    )


def _full_payload(**vehicle_overrides) -> dict:
    vehicle = {
        "plate_number": "12345",
        "plate_code": "A",
        "chassis_number": "CHS123",
        "vehicle_make": "Toyota",
        "vehicle_model": "Camry",
        "manufacturing_year": "2020",
        "registration_date": None,
        "traffic_file_number": None,
    }
    vehicle.update(vehicle_overrides)
    return {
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
        "vehicle": vehicle,
        "additional": {
            "phone": None,
            "email": None,
            "mileage": None,
            "vehicle_value": None,
            "accident_history": None,
            "claims_history": None,
            "coverage_preference": None,
        },
    }


def test_merge_two_mulkiya_docs_and_conflict_candidates():
    front = _doc("doc-a", DocumentCategory.mulkiya)
    back = _doc("doc-b", DocumentCategory.mulkiya)
    result = merge_document_extracted(
        per_document=[
            (
                front,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="115003681"),
                    plate_number=OptionalText(value="12345"),
                ),
            ),
            (
                back,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="8009090"),
                    chassis_number=OptionalText(value="CHS123"),
                ),
            ),
        ],
        model_name="gpt-4o",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["traffic_file_number"].issue == "conflict"
    assert by_field["traffic_file_number"].value is None
    assert by_field["plate_number"].value == "12345"
    assert by_field["chassis_number"].value == "CHS123"

    issue = next(i for i in result.issues if i.field == "traffic_file_number")
    assert issue.kind == "conflict"
    values = {c.value for c in issue.candidates}
    assert values == {"115003681", "8009090"}
    assert {c.document_id for c in issue.candidates} == {"doc-a", "doc-b"}


def test_build_review_conflicts_surfaces_critical_source_conflict():
    front = _doc("doc-a", DocumentCategory.mulkiya)
    back = _doc("doc-b", DocumentCategory.mulkiya_back)
    extraction = merge_document_extracted(
        per_document=[
            (
                front,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="115003681"),
                ),
            ),
            (
                back,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="8009090"),
                ),
            ),
        ],
        model_name="gpt-4o",
    )
    payload = ReviewPayload()
    conflicts = build_review_conflicts(extraction, payload)
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.field == "traffic_file_number"
    assert conflict.kind == "source_conflict"
    assert conflict.critical is True
    assert conflict.acknowledged is False
    assert {c.value for c in conflict.candidates} == {"115003681", "8009090"}
    assert unresolved_conflict_fields(conflicts, payload) == ["traffic_file_number"]


def test_upload_mulkiya_category_and_legacy_still_accepted(
    client: TestClient, auth_headers: dict[str, str]
):
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    response = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=[
            ("files", ("mul-a.png", _png_bytes((210, 200, 200)), "image/png")),
            ("files", ("mul-b.png", _png_bytes((200, 210, 200)), "image/png")),
            ("files", ("mul-legacy.png", _png_bytes((200, 200, 210)), "image/png")),
            ("categories", (None, "mulkiya")),
            ("categories", (None, "mulkiya")),
            ("categories", (None, "mulkiya_front")),
        ],
    )
    assert response.status_code == 201, response.text
    cats = {d["category"] for d in response.json()}
    assert "mulkiya" in cats
    assert "mulkiya_front" in cats
    assert len(response.json()) == 3


@pytest.fixture()
def conflicted_job(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    from app.config import get_settings
    from app.models import DocumentCategory as DC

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
        if document.category in {
            DC.mulkiya,
            DC.mulkiya_front,
            DC.mulkiya_back,
        }:
            # Distinct TC per file → critical source conflict
            # (avoid 800… helplines — those are now sanitized before merge)
            value = "115003681" if "a" in document.original_filename else "99887766"
            return DocumentVisionExtraction(
                plate_number=OptionalText(value="12345"),
                chassis_number=OptionalText(value="CHS123"),
                vehicle_make=OptionalText(value="Toyota"),
                vehicle_model=OptionalText(value="Camry"),
                manufacturing_year=OptionalText(value="2020"),
                traffic_file_number=OptionalText(value=value),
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
        ("mul-a.png", "mulkiya"),
        ("mul-b.png", "mulkiya"),
    ]:
        uploaded = client.post(
            f"/api/jobs/{job_id}/documents",
            headers=auth_headers,
            files=[
                ("files", (filename, _png_bytes(), "image/png")),
                ("categories", (None, category)),
            ],
        )
        assert uploaded.status_code == 201, uploaded.text

    extracted = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert extracted.status_code == 200, extracted.text
    get_settings.cache_clear()
    return extracted.json()


def test_confirm_blocked_until_critical_source_conflict_resolved(
    client: TestClient,
    auth_headers: dict[str, str],
    conflicted_job: dict,
):
    job_id = conflicted_job["id"]
    review = conflicted_job["review"]
    assert review is not None
    conflict_fields = {c["field"] for c in review["conflicts"]}
    assert "traffic_file_number" in conflict_fields
    tc_conflict = next(
        c for c in review["conflicts"] if c["field"] == "traffic_file_number"
    )
    assert tc_conflict["kind"] == "source_conflict"
    assert tc_conflict["critical"] is True
    assert len(tc_conflict["candidates"]) == 2

    payload = _full_payload()
    blocked = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": payload, "acknowledged_fields": []},
    )
    assert blocked.status_code == 400
    assert "traffic_file_number" in blocked.json()["detail"]["unresolved_conflicts"]

    # Ack alone without a value still blocks
    still_blocked = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={
            "payload": payload,
            "acknowledged_fields": ["traffic_file_number"],
        },
    )
    assert still_blocked.status_code == 400

    chosen = next(c["value"] for c in tc_conflict["candidates"])
    payload = _full_payload(traffic_file_number=chosen)
    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={
            "payload": payload,
            "acknowledged_fields": ["traffic_file_number"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["review"]["status"] == "confirmed"
    assert body["review"]["payload"]["vehicle"]["traffic_file_number"] == chosen


def test_document_change_clears_conflict_acknowledgements(
    client: TestClient,
    auth_headers: dict[str, str],
    conflicted_job: dict,
):
    job_id = conflicted_job["id"]
    review = conflicted_job["review"]
    tc_conflict = next(
        c for c in review["conflicts"] if c["field"] == "traffic_file_number"
    )
    chosen = tc_conflict["candidates"][0]["value"]
    payload = _full_payload(traffic_file_number=chosen)

    saved = client.put(
        f"/api/jobs/{job_id}/review",
        headers=auth_headers,
        json={
            "payload": payload,
            "acknowledged_fields": ["traffic_file_number"],
        },
    )
    assert saved.status_code == 200
    assert any(
        c["field"] == "traffic_file_number" and c["acknowledged"]
        for c in saved.json()["review"]["conflicts"]
    )

    added = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=[
            ("files", ("extra.png", _png_bytes((180, 180, 180)), "image/png")),
            ("categories", (None, "other")),
        ],
    )
    assert added.status_code == 201, added.text

    refreshed = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert refreshed["review"]["status"] == "draft"
    assert any(
        c["field"] == "traffic_file_number" and not c["acknowledged"]
        for c in refreshed["review"]["conflicts"]
    )
