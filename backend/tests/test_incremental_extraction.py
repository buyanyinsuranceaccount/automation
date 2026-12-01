from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import DocumentCategory as DC, DocumentExtraction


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


@pytest.fixture()
def counting_extractor(monkeypatch: pytest.MonkeyPatch):
    from app.config import get_settings

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    get_settings.cache_clear()
    calls: list[str] = []

    def fake_extractor(document, images, settings):
        calls.append(document.id)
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
                name_en=OptionalText(value="Sara Ahmed"),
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
    yield calls
    get_settings.cache_clear()


def test_incremental_extract_only_calls_openai_for_new_document(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
):
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    assert (
        _upload(
            client,
            auth_headers,
            job_id,
            "eid.png",
            "emirates_id",
            _png_bytes((180, 180, 220)),
        ).status_code
        == 201
    )
    assert (
        _upload(
            client,
            auth_headers,
            job_id,
            "lic.png",
            "driving_licence",
            _png_bytes((180, 220, 180)),
        ).status_code
        == 201
    )

    first = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert first.status_code == 200, first.text
    assert first.json()["extraction_stats"]["openai_calls"] == 2
    assert first.json()["extraction_stats"]["cache_hits"] == 0
    assert len(counting_extractor) == 2

    assert (
        _upload(
            client,
            auth_headers,
            job_id,
            "mul.png",
            "mulkiya_front",
            _png_bytes((220, 180, 180)),
        ).status_code
        == 201
    )

    second = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert second.status_code == 200, second.text
    stats = second.json()["extraction_stats"]
    assert stats["openai_calls"] == 1
    assert stats["cache_hits"] == 2
    assert stats["documents_considered"] == 3
    assert len(counting_extractor) == 3
    assert second.json()["extraction"]["vehicle"]["vehicle_make"] == "Toyota"


def test_force_reextract_calls_openai_for_all_documents(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
):
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((170, 170, 210))
    )
    _upload(
        client,
        auth_headers,
        job_id,
        "lic.png",
        "driving_licence",
        _png_bytes((170, 210, 170)),
    )

    assert (
        client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers).status_code
        == 200
    )
    assert len(counting_extractor) == 2

    forced = client.post(
        f"/api/jobs/{job_id}/extract?force=true",
        headers=auth_headers,
    )
    assert forced.status_code == 200
    assert forced.json()["extraction_stats"]["openai_calls"] == 2
    assert forced.json()["extraction_stats"]["cache_hits"] == 0
    assert forced.json()["extraction_stats"]["force"] is True
    assert len(counting_extractor) == 4


def test_cache_invalidated_when_model_settings_change(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
    monkeypatch: pytest.MonkeyPatch,
):
    from app.config import get_settings

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((160, 160, 200))
    )

    assert (
        client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers).status_code
        == 200
    )
    assert len(counting_extractor) == 1

    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o-mini-alternate")
    get_settings.cache_clear()

    again = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert again.status_code == 200
    assert again.json()["extraction_stats"]["openai_calls"] == 1
    assert again.json()["extraction_stats"]["cache_hits"] == 0
    assert len(counting_extractor) == 2
    get_settings.cache_clear()


def test_manual_corrections_preserved_with_incremental_cache(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
):
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((150, 150, 190))
    )
    _upload(
        client,
        auth_headers,
        job_id,
        "lic.png",
        "driving_licence",
        _png_bytes((150, 190, 150)),
    )

    extracted = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert extracted.status_code == 200
    payload = {
        "customer": {
            **extracted.json()["review"]["payload"]["customer"],
            "name_en": "Manual Override",
        },
        "driving_licence": extracted.json()["review"]["payload"]["driving_licence"],
        "vehicle": extracted.json()["review"]["payload"]["vehicle"],
        "additional": extracted.json()["review"]["payload"]["additional"],
    }
    assert (
        client.put(
            f"/api/jobs/{job_id}/review",
            headers=auth_headers,
            json={"payload": payload, "acknowledged_fields": []},
        ).status_code
        == 200
    )

    _upload(
        client,
        auth_headers,
        job_id,
        "mul.png",
        "mulkiya_front",
        _png_bytes((190, 150, 150)),
    )
    again = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert again.status_code == 200
    assert again.json()["extraction_stats"]["openai_calls"] == 1
    assert again.json()["review"]["payload"]["customer"]["name_en"] == "Manual Override"
    assert again.json()["review"]["status"] == "draft"
    assert again.json()["review"]["confirmed_at"] is None


def test_document_extraction_rows_persist_per_document(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
):
    from app.db import SessionLocal, get_engine

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((140, 140, 180))
    )
    assert (
        client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers).status_code
        == 200
    )

    get_engine()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        rows = db.query(DocumentExtraction).filter(DocumentExtraction.job_id == job_id).all()
        assert len(rows) == 1
        assert rows[0].status.value == "success"
        assert rows[0].payload_json
        assert rows[0].content_sha256
        assert rows[0].cache_key
    finally:
        db.close()


def test_removed_document_no_longer_contributes_to_combined_result(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
):
    from app.db import SessionLocal, get_engine
    from app.models import Document

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((130, 130, 170))
    )
    _upload(
        client,
        auth_headers,
        job_id,
        "lic.png",
        "driving_licence",
        _png_bytes((130, 170, 130)),
    )

    first = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert first.status_code == 200
    assert first.json()["extraction"]["driving_licence"]["licence_number"] == "DL123"
    assert first.json()["extraction_stats"]["openai_calls"] == 2

    get_engine()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        licence = (
            db.query(Document)
            .filter(
                Document.job_id == job_id,
                Document.category == DC.driving_licence,
            )
            .one()
        )
        db.delete(licence)
        db.commit()
    finally:
        db.close()

    again = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert again.status_code == 200
    body = again.json()
    assert body["extraction_stats"]["openai_calls"] == 0
    assert body["extraction_stats"]["cache_hits"] == 1
    assert body["extraction"]["driving_licence"]["licence_number"] is None
    assert body["extraction"]["customer"]["emirates_id_number"] == "784-1111-2222222-3"

    db = SessionLocal()
    try:
        remaining = (
            db.query(DocumentExtraction)
            .filter(DocumentExtraction.job_id == job_id)
            .all()
        )
        assert len(remaining) == 1
    finally:
        db.close()


def test_reextract_flags_review_conflicts_and_clears_confirmation(
    client: TestClient,
    auth_headers: dict[str, str],
    counting_extractor: list[str],
    monkeypatch: pytest.MonkeyPatch,
):
    from app.config import get_settings
    from app.extraction_schema import DocumentVisionExtraction, OptionalText

    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    _upload(
        client, auth_headers, job_id, "eid.png", "emirates_id", _png_bytes((120, 120, 160))
    )
    _upload(
        client,
        auth_headers,
        job_id,
        "lic.png",
        "driving_licence",
        _png_bytes((120, 160, 120)),
    )
    _upload(
        client,
        auth_headers,
        job_id,
        "mul.png",
        "mulkiya_front",
        _png_bytes((160, 120, 120)),
    )

    first = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert first.status_code == 200

    confirm_payload = {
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
            "licence_place_of_issue": None,
            "licence_issuing_authority": None,
        },
        "vehicle": {
            "plate_number": "12345",
            "plate_code": None,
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
    confirmed = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        headers=auth_headers,
        json={"payload": confirm_payload, "acknowledged_fields": []},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["review"]["status"] == "confirmed"

    def conflicting_extractor(document, images, settings):
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=OptionalText(value="Different Name"),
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
        conflicting_extractor,
    )
    get_settings.cache_clear()

    forced = client.post(
        f"/api/jobs/{job_id}/extract?force=true",
        headers=auth_headers,
    )
    assert forced.status_code == 200, forced.text
    body = forced.json()
    assert body["review"]["status"] == "draft"
    assert body["review"]["confirmed_at"] is None
    conflict_fields = {c["field"] for c in body["review"]["conflicts"]}
    assert "name_en" in conflict_fields
    assert body["review"]["payload"]["customer"]["name_en"] == "Sara Ahmed"
    assert body["extraction"]["customer"]["name_en"] == "Different Name"
