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


def test_merge_two_mulkiya_docs_resolves_without_blocking():
    """Two Mulkiya pages disagree: no blocking; the first page in order is used."""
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
    assert by_field["traffic_file_number"].value == "115003681"
    assert by_field["traffic_file_number"].issue == "none"
    assert by_field["plate_number"].value == "12345"
    assert by_field["chassis_number"].value == "CHS123"
    assert [i for i in result.issues if i.kind == "conflict"] == []
def test_merge_eid_vs_licence_name_uses_emirates_id_only():
    """Name, DOB and nationality come from Emirates ID only; licence never overrides."""
    eid = _doc("doc-eid", DocumentCategory.emirates_id)
    lic = _doc("doc-lic", DocumentCategory.driving_licence)
    result = merge_document_extracted(
        per_document=[
            (
                eid,
                DocumentVisionExtraction(
                    name_en=OptionalText(value="Jane Doe"),
                    emirates_id_number=OptionalText(value="784-0000-0000000-1"),
                ),
            ),
            (
                lic,
                DocumentVisionExtraction(
                    name_en=OptionalText(value="John Doe"),
                    licence_number=OptionalText(value="123456"),
                ),
            ),
        ],
        model_name="gpt-4o",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["name_en"].value == "Jane Doe"
    assert by_field["name_en"].source_category == DocumentCategory.emirates_id
    assert by_field["name_en"].issue == "none"
    assert by_field["name_en"].reason == "ok"
    assert [i for i in result.issues if i.kind == "conflict"] == []
def test_build_review_conflicts_never_blocks_two_mulkiya_pages():
    """Source disagreement no longer creates a review blocker."""
    front = _doc("doc-a", DocumentCategory.mulkiya)
    back = _doc("doc-b", DocumentCategory.mulkiya_back)
    extraction = merge_document_extracted(
        per_document=[
            (front, DocumentVisionExtraction(traffic_file_number=OptionalText(value="115003681"))),
            (back, DocumentVisionExtraction(traffic_file_number=OptionalText(value="8009090"))),
        ],
        model_name="gpt-4o",
    )
    payload = ReviewPayload()
    conflicts = build_review_conflicts(extraction, payload)
    assert conflicts == []
    assert unresolved_conflict_fields(conflicts, payload) == []
def test_build_review_conflicts_auto_resolved_eid_name_is_not_blocking():
    """EID vs DL name conflict is auto-resolved — build_review_conflicts produces no blocker."""
    eid = _doc("doc-eid", DocumentCategory.emirates_id)
    lic = _doc("doc-lic", DocumentCategory.driving_licence)
    extraction = merge_document_extracted(
        per_document=[
            (
                eid,
                DocumentVisionExtraction(
                    name_en=OptionalText(value="Sara Ahmed"),
                    emirates_id_number=OptionalText(value="784-1111-2222222-3"),
                ),
            ),
            (
                lic,
                DocumentVisionExtraction(
                    name_en=OptionalText(value="Sara Ahmed Mismatch"),
                    licence_number=OptionalText(value="DL123"),
                ),
            ),
        ],
        model_name="gpt-4o",
    )
    # Auto-resolved: value present, no blocking conflict.
    by_field = {f.field: f for f in extraction.fields}
    assert by_field["name_en"].value == "Sara Ahmed"
    assert by_field["name_en"].issue == "none"

    payload = ReviewPayload()
    conflicts = build_review_conflicts(extraction, payload)
    conflict_fields = {c.field for c in conflicts}
    assert "name_en" not in conflict_fields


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




