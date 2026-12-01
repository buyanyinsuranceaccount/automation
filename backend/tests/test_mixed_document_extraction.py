"""OCR v7: mixed-document detection, merge provenance, cache, single-doc compat."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory, DocumentExtraction
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    SYSTEM_PROMPT,
    build_extraction_cache_key,
    coerce_category_identifier_fields,
    contribution_fields_for_document,
    detect_evidenced_document_types,
    finalize_document_extraction,
    merge_document_extracted,
    provenance_category_for_field,
)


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


def test_prompt_and_versions_v7_mixed_document_rules():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    assert "Mixed documents" in SYSTEM_PROMPT or "mixed documents" in SYSTEM_PROMPT.lower()
    assert "hint" in SYSTEM_PROMPT.lower()
    assert "name, nationality, date of birth" in SYSTEM_PROMPT.lower()


def test_detect_requires_strong_identifiers_not_shared_fields():
    name_only = DocumentVisionExtraction(
        name_en=OptionalText(value="Sara Ahmed"),
        nationality=OptionalText(value="ARE"),
        date_of_birth=OptionalText(value="1990-01-15"),
    )
    assert detect_evidenced_document_types(name_only) == frozenset()

    eid = DocumentVisionExtraction(
        name_en=OptionalText(value="Sara Ahmed"),
        emirates_id_number=OptionalText(value="784-1111-2222222-3"),
    )
    assert detect_evidenced_document_types(eid) == frozenset(
        {DocumentCategory.emirates_id}
    )

    licence = DocumentVisionExtraction(
        name_en=OptionalText(value="Sara Ahmed"),
        licence_number=OptionalText(value="DL123"),
    )
    assert detect_evidenced_document_types(licence) == frozenset(
        {DocumentCategory.driving_licence}
    )

    licence_tc_only = DocumentVisionExtraction(
        licence_traffic_code=OptionalText(value="11096396"),
    )
    assert detect_evidenced_document_types(licence_tc_only) == frozenset(
        {DocumentCategory.driving_licence}
    )

    mulkiya = DocumentVisionExtraction(
        chassis_number=OptionalText(value="CHS123"),
        plate_number=OptionalText(value="62072"),
    )
    assert detect_evidenced_document_types(mulkiya) == frozenset(
        {DocumentCategory.mulkiya}
    )

    make_only = DocumentVisionExtraction(vehicle_make=OptionalText(value="Toyota"))
    assert detect_evidenced_document_types(make_only) == frozenset()


def test_mixed_eid_and_licence_one_image_uploaded_as_emirates_id():
    doc = _doc("mixed-front", DocumentCategory.emirates_id)
    raw = DocumentVisionExtraction(
        name_en=OptionalText(value="Sara Ahmed"),
        emirates_id_number=OptionalText(value="784-1111-2222222-3"),
        date_of_birth=OptionalText(value="1990-01-15"),
        nationality=OptionalText(value="ARE"),
        licence_number=OptionalText(value="DL999"),
        licence_place_of_issue=OptionalText(value="Abu Dhabi"),
        licence_traffic_code=OptionalText(value="11096396"),
    )
    finalized = finalize_document_extraction(DocumentCategory.emirates_id, raw)
    result = merge_document_extracted(
        per_document=[(doc, finalized)],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}

    assert by_field["emirates_id_number"].value == "784-1111-2222222-3"
    assert by_field["emirates_id_number"].source_category == DocumentCategory.emirates_id
    assert by_field["licence_number"].value == "DL999"
    assert by_field["licence_number"].source_category == DocumentCategory.driving_licence
    assert by_field["licence_traffic_code"].value == "11096396"
    assert by_field["licence_traffic_code"].source_category == DocumentCategory.driving_licence
    assert by_field["name_en"].source_category == DocumentCategory.emirates_id
    assert result.customer.emirates_id_number == "784-1111-2222222-3"
    assert result.driving_licence.licence_number == "DL999"
    # No Mulkiya evidence → vehicle still document_not_uploaded
    assert by_field["chassis_number"].reason == "document_not_uploaded"


def test_mixed_eid_and_licence_uploaded_as_driving_licence():
    doc = _doc("mixed-back", DocumentCategory.driving_licence)
    raw = DocumentVisionExtraction(
        emirates_id_number=OptionalText(value="784-9999-8888888-1"),
        id_expiry=OptionalText(value="2030-01-01"),
        licence_number=OptionalText(value="DL555"),
        licence_expiry_date=OptionalText(value="2028-06-01"),
        name_en=OptionalText(value="Omar Ali"),
    )
    finalized = finalize_document_extraction(DocumentCategory.driving_licence, raw)
    result = merge_document_extracted(
        per_document=[(doc, finalized)],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["licence_number"].value == "DL555"
    assert by_field["licence_number"].source_category == DocumentCategory.driving_licence
    assert by_field["emirates_id_number"].value == "784-9999-8888888-1"
    assert by_field["emirates_id_number"].source_category == DocumentCategory.emirates_id
    assert by_field["id_expiry"].value == "2030-01-01"
    # Name is an Emirates ID field: the mixed image's name is attributed to Emirates ID.
    assert by_field["name_en"].source_category == DocumentCategory.emirates_id


def test_mulkiya_front_and_back_same_image_preserved():
    doc = _doc("mul-both", DocumentCategory.mulkiya)
    raw = DocumentVisionExtraction(
        vehicle_owner=OptionalText(value="Owner Person"),
        plate_raw=OptionalText(value="T/62072"),
        chassis_number=OptionalText(value="CHS999"),
        traffic_file_number=OptionalText(value="115003681"),
        vehicle_make=OptionalText(value="Toyota"),
        vehicle_model=OptionalText(value="Camry"),
        manufacturing_year=OptionalText(value="2020"),
        registration_date=OptionalText(value="15/03/2020"),
    )
    finalized = finalize_document_extraction(DocumentCategory.mulkiya, raw)
    assert finalized.plate_code.value == "T"
    assert finalized.plate_number.value == "62072"
    result = merge_document_extracted(
        per_document=[(doc, finalized)],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["vehicle_owner"].value == "Owner Person"
    assert by_field["chassis_number"].value == "CHS999"
    assert by_field["traffic_file_number"].value == "115003681"
    assert by_field["plate_number"].value == "62072"
    assert by_field["registration_date"].value == "2020-03-15"
    assert by_field["emirates_id_number"].reason == "document_not_uploaded"


def test_single_document_upload_unchanged():
    eid = _doc("eid", DocumentCategory.emirates_id)
    raw = DocumentVisionExtraction(
        name_en=OptionalText(value="Only EID"),
        emirates_id_number=OptionalText(value="784-0000-1111111-2"),
        date_of_birth=OptionalText(value="1988-05-05"),
        nationality=OptionalText(value="ARE"),
        # Hallucinated licence place without licence evidence — must not contribute
        licence_place_of_issue=OptionalText(value="Dubai"),
        vehicle_make=OptionalText(value="Toyota"),
    )
    finalized = finalize_document_extraction(DocumentCategory.emirates_id, raw)
    relevant = contribution_fields_for_document(
        DocumentCategory.emirates_id, finalized
    )
    assert "licence_place_of_issue" not in relevant
    assert "vehicle_make" not in relevant

    result = merge_document_extracted(
        per_document=[(eid, finalized)],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["emirates_id_number"].value == "784-0000-1111111-2"
    assert by_field["licence_number"].reason == "document_not_uploaded"
    assert by_field["licence_place_of_issue"].value is None
    assert by_field["vehicle_make"].reason == "document_not_uploaded"


def test_uncertain_mixed_identifiers_not_silently_discarded():
    doc = _doc("mixed-unc", DocumentCategory.emirates_id)
    raw = DocumentVisionExtraction(
        emirates_id_number=OptionalText(value="784-1111-2222222-3", uncertain=True),
        licence_number=OptionalText(value="DL?", uncertain=True),
    )
    finalized = finalize_document_extraction(DocumentCategory.emirates_id, raw)
    result = merge_document_extracted(
        per_document=[(doc, finalized)],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["emirates_id_number"].value == "784-1111-2222222-3"
    assert by_field["emirates_id_number"].issue == "none"
    assert by_field["licence_number"].value == "DL?"
    assert by_field["licence_number"].issue == "none"
    assert by_field["licence_number"].source_category == DocumentCategory.driving_licence


def test_conflict_across_separate_docs_auto_resolves_to_eid():
    """EID vs DL name conflict is auto-resolved — Emirates ID wins, no blocking."""
    eid = _doc("eid", DocumentCategory.emirates_id)
    lic = _doc("lic", DocumentCategory.driving_licence)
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
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    # Auto-resolved to Emirates ID value.
    assert by_field["name_en"].value == "Jane Doe"
    assert by_field["name_en"].issue == "none"
    assert by_field["name_en"].reason == "ok"
    assert by_field["emirates_id_number"].value == "784-0000-0000000-1"
    assert by_field["licence_number"].value == "123456"
    # Disagreement is never recorded as a conflict issue.
    assert not [i for i in result.issues if i.kind == "conflict"]


def test_provenance_prefers_upload_when_valid_source():
    detected = frozenset(
        {DocumentCategory.emirates_id, DocumentCategory.driving_licence}
    )
    assert (
        provenance_category_for_field(
            "emirates_id_number", DocumentCategory.emirates_id, detected
        )
        == DocumentCategory.emirates_id
    )
    assert (
        provenance_category_for_field(
            "licence_number", DocumentCategory.emirates_id, detected
        )
        == DocumentCategory.driving_licence
    )
    assert (
        provenance_category_for_field(
            "name_en", DocumentCategory.emirates_id, detected
        )
        == DocumentCategory.emirates_id
    )


def test_coerce_preserves_mulkiya_when_evidenced_alongside_licence_hint():
    """DL upload category alone must not wipe Mulkiya when Mulkiya is evidenced."""
    raw = DocumentVisionExtraction(
        licence_number=OptionalText(value="DL1"),
        licence_traffic_code=OptionalText(value="111"),
        chassis_number=OptionalText(value="CHS1"),
        plate_number=OptionalText(value="12345"),
        traffic_file_number=OptionalText(value="999"),
    )
    detected = detect_evidenced_document_types(raw)
    assert DocumentCategory.driving_licence in detected
    assert DocumentCategory.mulkiya in detected
    coerced = coerce_category_identifier_fields(
        DocumentCategory.driving_licence, raw, detected_types=detected
    )
    assert coerced.licence_traffic_code.value == "111"
    assert coerced.traffic_file_number.value == "999"
    assert coerced.chassis_number.value == "CHS1"
    assert coerced.plate_number.value == "12345"


def test_cache_key_includes_v7_and_differs_from_legacy(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(openai_max_pdf_pages=8)
    v7 = build_extraction_cache_key(
        content_sha256="abc",
        model_name="gpt-5.4-mini",
        category=DocumentCategory.emirates_id,
        settings=settings,
    )
    import app.services.extract as extract_mod

    monkeypatch.setattr(extract_mod, "EXTRACTION_PROMPT_VERSION", "6")
    monkeypatch.setattr(extract_mod, "EXTRACTION_SCHEMA_VERSION", "6")
    legacy = build_extraction_cache_key(
        content_sha256="abc",
        model_name="gpt-5.4-mini",
        category=DocumentCategory.emirates_id,
        settings=settings,
    )
    assert v7 != legacy


def test_mixed_image_one_openai_call_and_cache_reuse(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    from app.config import get_settings

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    get_settings.cache_clear()
    calls: list[str] = []

    def fake_extractor(document, images, settings):
        calls.append(document.id)
        return DocumentVisionExtraction(
            name_en=OptionalText(value="Sara Ahmed"),
            emirates_id_number=OptionalText(value="784-1111-2222222-3"),
            date_of_birth=OptionalText(value="1990-01-15"),
            nationality=OptionalText(value="ARE"),
            licence_number=OptionalText(value="DL123"),
            licence_place_of_issue=OptionalText(value="Abu Dhabi"),
        )

    monkeypatch.setattr(
        "app.services.extract.default_openai_extractor",
        fake_extractor,
    )

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    assert (
        _upload(
            client,
            auth_headers,
            job_id,
            "mixed.png",
            "emirates_id",
            _png_bytes((190, 190, 210)),
        ).status_code
        == 201
    )

    first = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["extraction"]["customer"]["emirates_id_number"] == "784-1111-2222222-3"
    assert body["extraction"]["driving_licence"]["licence_number"] == "DL123"
    assert body["extraction_stats"]["openai_calls"] == 1
    assert len(calls) == 1

    second = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert second.status_code == 200, second.text
    assert second.json()["extraction_stats"]["openai_calls"] == 0
    assert second.json()["extraction_stats"]["cache_hits"] == 1
    assert len(calls) == 1
    assert second.json()["extraction"]["driving_licence"]["licence_number"] == "DL123"

    from app.db import SessionLocal

    assert SessionLocal is not None
    db = SessionLocal()
    try:
        row = (
            db.query(DocumentExtraction)
            .filter(DocumentExtraction.job_id == job_id)
            .one()
        )
        assert row.prompt_version == "7"
        assert row.schema_version == "7"
    finally:
        db.close()

    get_settings.cache_clear()
