from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    SYSTEM_PROMPT,
    _category_extraction_instructions,
    build_extraction_cache_key,
    merge_document_extracted,
    normalize_extraction_dates,
    normalize_unambiguous_date,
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
            "id_expiry": None,
        },
        "driving_licence": {
            "licence_number": "DL123",
            "licence_issue_date": None,
            "licence_expiry_date": None,
            "licence_place_of_issue": "Abu Dhabi",
            "licence_issuing_authority": None,
        },
        "vehicle": {
            "plate_number": "12345",
            "plate_code": "A",
            "chassis_number": "CHS123",
            "vehicle_make": "Toyota",
            "vehicle_model": "Camry",
            "manufacturing_year": "2020",
            "registration_date": "2020-03-15",
            "traffic_file_number": "987654",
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


def test_prompt_and_schema_disambiguate_label_value_confusion():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    assert "VALUES only" in SYSTEM_PROMPT or "values only" in SYSTEM_PROMPT.lower()
    assert "سلطة الترخيص" in SYSTEM_PROMPT
    assert "plate_code" in SYSTEM_PROMPT
    assert "traffic_file_number" in SYSTEM_PROMPT
    assert "Reg. Date" in SYSTEM_PROMPT
    assert "Never invent, normalize beyond literal transcription" not in SYSTEM_PROMPT

    schema = DocumentVisionExtraction.model_json_schema()
    props = schema["properties"]
    assert "سلطة الترخيص" in props["licence_place_of_issue"]["description"]
    assert "Abu Dhabi" in props["licence_place_of_issue"]["description"]
    assert "T.C." in props["plate_code"]["description"]
    assert "null" in props["plate_code"]["description"].lower()
    assert "T.C." in props["traffic_file_number"]["description"]
    assert "Reg. Date" in props["registration_date"]["description"]

    licence_hint = _category_extraction_instructions(DocumentCategory.driving_licence)
    assert "licence_place_of_issue" in licence_hint
    assert "سلطة الترخيص" in licence_hint

    mulkiya_hint = _category_extraction_instructions(DocumentCategory.mulkiya_front)
    assert "plate_raw" in mulkiya_hint
    assert "vehicle_owner" in mulkiya_hint
    assert "T.C. No." in mulkiya_hint
    assert "Reg. Date" in mulkiya_hint
    assert "plate_code" in mulkiya_hint


def test_merge_preserves_model_field_choices_without_hardcoded_corrections():
    """Prove we do not silently remap T.C. No. or Arabic labels after the model."""
    licence = Document(
        id="doc-lic",
        job_id="job-1",
        category=DocumentCategory.driving_licence,
        original_filename="lic.png",
        stored_filename="lic.png",
        relative_path="uploads/job-1/lic.png",
        content_type="image/png",
        size_bytes=10,
    )
    mulkiya = Document(
        id="doc-mul",
        job_id="job-1",
        category=DocumentCategory.mulkiya_front,
        original_filename="mul.png",
        stored_filename="mul.png",
        relative_path="uploads/job-1/mul.png",
        content_type="image/png",
        size_bytes=10,
    )

    # Synthetic "confused" model output reproducing observed bugs
    bad_licence = DocumentVisionExtraction(
        licence_number=OptionalText(value="DL123"),
        licence_place_of_issue=OptionalText(value="سلطة الترخيص"),
        name_en=OptionalText(value="Sara Ahmed"),
    )
    bad_mulkiya = DocumentVisionExtraction(
        plate_number=OptionalText(value="12345"),
        plate_code=OptionalText(value="987654"),  # wrongly used T.C. No.
        traffic_file_number=OptionalText(value=None),
        registration_date=OptionalText(value=None),
        chassis_number=OptionalText(value="CHS123"),
        vehicle_make=OptionalText(value="Toyota"),
        vehicle_model=OptionalText(value="Camry"),
        manufacturing_year=OptionalText(value="2020"),
    )

    result = merge_document_extracted(
        per_document=[(licence, bad_licence), (mulkiya, bad_mulkiya)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}

    # Merge must not invent Abu Dhabi or move T.C. into traffic_file_number
    assert by_field["licence_place_of_issue"].value == "سلطة الترخيص"
    assert by_field["plate_code"].value == "987654"
    assert by_field["traffic_file_number"].value is None
    assert by_field["registration_date"].value is None


def test_normalize_unambiguous_dates_only():
    assert normalize_unambiguous_date("15/03/2020") == "2020-03-15"
    assert normalize_unambiguous_date("15-03-2020") == "2020-03-15"
    assert normalize_unambiguous_date("2020-03-15") == "2020-03-15"
    assert normalize_unambiguous_date("March 2020") == "March 2020"
    assert normalize_unambiguous_date("32/01/2020") == "32/01/2020"
    assert normalize_unambiguous_date(None) is None

    parsed = DocumentVisionExtraction(
        registration_date=OptionalText(value="15/03/2020"),
        licence_issue_date=OptionalText(value="01-12-2019"),
        date_of_birth=OptionalText(value="circa 1990"),
        plate_code=OptionalText(value="987654"),
        traffic_file_number=OptionalText(value=None),
    )
    normalized = normalize_extraction_dates(parsed)
    assert normalized.registration_date.value == "2020-03-15"
    assert normalized.licence_issue_date.value == "2019-12-01"
    assert normalized.date_of_birth.value == "circa 1990"
    # Date helper must not remapped plate vs traffic fields
    assert normalized.plate_code.value == "987654"
    assert normalized.traffic_file_number.value is None


def test_cache_key_changes_when_prompt_or_schema_version_changes(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(openai_max_pdf_pages=8)
    base = build_extraction_cache_key(
        content_sha256="abc",
        model_name="gpt-4o-mini",
        category=DocumentCategory.mulkiya_front,
        settings=settings,
    )

    import app.services.extract as extract_mod

    monkeypatch.setattr(extract_mod, "EXTRACTION_PROMPT_VERSION", "legacy-1")
    changed_prompt = build_extraction_cache_key(
        content_sha256="abc",
        model_name="gpt-4o-mini",
        category=DocumentCategory.mulkiya_front,
        settings=settings,
    )
    assert changed_prompt != base

    monkeypatch.setattr(extract_mod, "EXTRACTION_PROMPT_VERSION", "7")
    monkeypatch.setattr(extract_mod, "EXTRACTION_SCHEMA_VERSION", "legacy-1")
    changed_schema = build_extraction_cache_key(
        content_sha256="abc",
        model_name="gpt-4o-mini",
        category=DocumentCategory.mulkiya_front,
        settings=settings,
    )
    assert changed_schema != base


def test_reextract_preserves_manual_corrections_after_disambiguation_versions(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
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
                licence_place_of_issue=OptionalText(value="سلطة الترخيص"),
                name_en=OptionalText(value="Sara Ahmed"),
            )
        if document.category == DC.mulkiya_front:
            return DocumentVisionExtraction(
                plate_number=OptionalText(value="12345"),
                plate_code=OptionalText(value="987654"),
                traffic_file_number=OptionalText(value=None),
                registration_date=OptionalText(value=None),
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

    first = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert first.status_code == 200, first.text

    corrected = _full_payload()
    corrected["driving_licence"]["licence_place_of_issue"] = "Abu Dhabi"
    corrected["vehicle"]["plate_code"] = "A"
    corrected["vehicle"]["traffic_file_number"] = "987654"
    corrected["vehicle"]["registration_date"] = "2020-03-15"

    saved = client.put(
        f"/api/jobs/{job_id}/review",
        headers=auth_headers,
        json={"payload": corrected, "acknowledged_fields": []},
    )
    assert saved.status_code == 200, saved.text

    # Force re-extract with still-confused model output
    again = client.post(
        f"/api/jobs/{job_id}/extract?force=true",
        headers=auth_headers,
    )
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["review"]["payload"]["driving_licence"][
        "licence_place_of_issue"
    ] == "Abu Dhabi"
    assert body["review"]["payload"]["vehicle"]["plate_code"] == "A"
    assert body["review"]["payload"]["vehicle"]["traffic_file_number"] == "987654"
    assert body["review"]["payload"]["vehicle"]["registration_date"] == "2020-03-15"
    conflict_fields = {c["field"] for c in body["review"]["conflicts"]}
    assert "licence_place_of_issue" in conflict_fields
    assert body["review"]["status"] == "draft"
    get_settings.cache_clear()
