from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.services.extract import merge_document_extracted


def _png_bytes(color: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    image = Image.new("RGB", (32, 32), color=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _upload_job_with_docs(
    client: TestClient,
    auth_headers: dict[str, str],
    items: list[tuple[str, str, bytes, str]],
) -> str:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    assert create.status_code == 201
    job_id = create.json()["id"]

    files = []
    for filename, category, content, content_type in items:
        files.append(("files", (filename, content, content_type)))
        files.append(("categories", (None, category)))

    response = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=files,
    )
    assert response.status_code == 201, response.text
    return job_id


def test_merge_marks_missing_and_resolves_source_disagreement() -> None:
    emirates = Document(
        id="doc-eid",
        job_id="job-1",
        category=DocumentCategory.emirates_id,
        original_filename="eid.png",
        stored_filename="a.png",
        relative_path="uploads/job-1/a.png",
        content_type="image/png",
        size_bytes=10,
    )
    licence = Document(
        id="doc-lic",
        job_id="job-1",
        category=DocumentCategory.driving_licence,
        original_filename="lic.png",
        stored_filename="b.png",
        relative_path="uploads/job-1/b.png",
        content_type="image/png",
        size_bytes=10,
    )

    eid_extract = DocumentVisionExtraction(
        name_en=OptionalText(value="Jane Doe"),
        emirates_id_number=OptionalText(value="784-0000-0000000-1"),
        # DOB intentionally missing
    )
    lic_extract = DocumentVisionExtraction(
        name_en=OptionalText(value="John Doe"),  # conflicts with Emirates ID name
        licence_number=OptionalText(value="123456"),
    )

    result = merge_document_extracted(
        per_document=[(emirates, eid_extract), (licence, lic_extract)],
        model_name="gpt-4o-mini",
    )

    by_field = {f.field: f for f in result.fields}
    assert by_field["emirates_id_number"].value == "784-0000-0000000-1"
    assert by_field["emirates_id_number"].issue == "none"
    assert by_field["emirates_id_number"].reason == "ok"
    assert by_field["date_of_birth"].issue == "missing"
    assert by_field["date_of_birth"].reason == "not_extracted"
    assert "could not be identified" in (by_field["date_of_birth"].issue_detail or "")

    # name_en: EID vs DL conflict — auto-resolved using Emirates ID as authority.
    assert by_field["name_en"].value == "Jane Doe"
    assert by_field["name_en"].issue == "none"
    assert by_field["name_en"].reason == "ok"
    assert result.customer.name_en == "Jane Doe"

    # Disagreement never blocks and never creates a conflict issue.
    assert not [i for i in result.issues if i.kind == "conflict"]

    assert by_field["plate_number"].reason == "document_not_uploaded"
    assert "Document not uploaded" in (by_field["plate_number"].issue_detail or "")
    assert result.customer.emirates_id_number == "784-0000-0000000-1"
    assert any(i.kind == "missing" and i.field == "date_of_birth" for i in result.issues)


def test_merge_flags_uncertain_without_confidence_scores() -> None:
    doc = Document(
        id="doc-1",
        job_id="job-1",
        category=DocumentCategory.mulkiya_front,
        original_filename="m.png",
        stored_filename="m.png",
        relative_path="uploads/job-1/m.png",
        content_type="image/png",
        size_bytes=10,
    )
    extraction = DocumentVisionExtraction(
        plate_number=OptionalText(value="A 12345", uncertain=True),
        chassis_number=OptionalText(value=None, uncertain=True),
    )
    result = merge_document_extracted(
        per_document=[(doc, extraction)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}
    # Uncertain readings are used as-is; no "needs verification" state.
    assert by_field["plate_number"].issue == "none"
    assert by_field["plate_number"].reason == "ok"
    assert by_field["plate_number"].value == "A 12345"
    assert by_field["chassis_number"].issue == "missing"
    assert by_field["chassis_number"].value is None
    assert not [i for i in result.issues if i.kind == "uncertain"]
    assert by_field["emirates_id_number"].reason == "document_not_uploaded"
    assert not hasattr(by_field["plate_number"], "confidence")


def test_extract_requires_auth(client: TestClient) -> None:
    response = client.post("/api/jobs/not-a-real-id/extract")
    assert response.status_code == 401


def test_extract_requires_api_key(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import get_settings

    monkeypatch.setenv("OPENAI_API_KEY", "")
    get_settings.cache_clear()

    job_id = _upload_job_with_docs(
        client,
        auth_headers,
        [("eid.png", "emirates_id", _png_bytes(), "image/png")],
    )
    response = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert response.status_code == 503
    assert "OpenAI API key" in response.json()["detail"]
    get_settings.cache_clear()


def test_extract_with_mocked_openai(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import get_settings
    from app.models import DocumentCategory as DC

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o-mini")
    get_settings.cache_clear()

    def fake_extractor(document, images, settings):
        assert images, "expected prepared vision images"
        assert settings.openai_api_key == "sk-test-not-real"
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=OptionalText(value="Sara Ahmed"),
                name_ar=OptionalText(value="سارة أحمد"),
                emirates_id_number=OptionalText(value="784-1111-2222222-3"),
                date_of_birth=OptionalText(value="1990-01-15"),
                nationality=OptionalText(value="ARE"),
                id_expiry=OptionalText(value="2030-01-01"),
            )
        if document.category == DC.mulkiya_front:
            return DocumentVisionExtraction(
                plate_number=OptionalText(value="12345"),
                plate_code=OptionalText(value="A"),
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

    job_id = _upload_job_with_docs(
        client,
        auth_headers,
        [
            ("eid.png", "emirates_id", _png_bytes((180, 180, 220)), "image/png"),
            ("mulkiya.png", "mulkiya_front", _png_bytes((180, 220, 180)), "image/png"),
        ],
    )

    response = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "review"
    assert body["extraction"] is not None
    assert body["extraction"]["customer"]["name_en"] == "Sara Ahmed"
    assert body["extraction"]["customer"]["name_ar"] == "سارة أحمد"
    assert body["extraction"]["vehicle"]["vehicle_make"] == "Toyota"
    assert body["extraction"]["model"] == "gpt-4o-mini"
    assert "confidence" not in body["extraction"]["fields"][0]

    fetched = client.get(f"/api/jobs/{job_id}", headers=auth_headers)
    assert fetched.status_code == 200
    assert fetched.json()["extraction"]["customer"]["emirates_id_number"] == (
        "784-1111-2222222-3"
    )
    get_settings.cache_clear()


def test_pdf_page_limit_is_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fitz

    from app.config import Settings
    from app.services.media import prepare_vision_images
    from fastapi import HTTPException

    pdf_path = tmp_path / "multi.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    doc.save(pdf_path)
    doc.close()

    settings = Settings(openai_max_pdf_pages=2, data_dir=tmp_path)
    with pytest.raises(HTTPException) as exc:
        prepare_vision_images(
            absolute_path=pdf_path,
            content_type="application/pdf",
            settings=settings,
        )
    assert exc.value.status_code == 400
    assert "Pages are not silently skipped" in str(exc.value.detail)
