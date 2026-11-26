from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import DocumentCategory as DC


def _png_bytes(color: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    image = Image.new("RGB", (32, 32), color=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _upload(
    client: TestClient,
    auth_headers: dict[str, str],
    job_id: str,
    items: list[tuple[str, str, bytes]],
):
    files = []
    for filename, category, content in items:
        files.append(("files", (filename, content, "image/png")))
        files.append(("categories", (None, category)))
    return client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=files,
    )


def test_multiple_categories_one_job(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    create = client.post("/api/jobs", json={"notes": "multi"}, headers=auth_headers)
    job_id = create.json()["id"]

    response = _upload(
        client,
        auth_headers,
        job_id,
        [
            ("eid.png", "emirates_id", _png_bytes((210, 210, 230))),
            ("licence.png", "driving_licence", _png_bytes((210, 230, 210))),
            ("mulkiya-f.png", "mulkiya_front", _png_bytes((230, 210, 210))),
            ("mulkiya-b.png", "mulkiya_back", _png_bytes((220, 220, 200))),
            ("other.png", "other", _png_bytes((200, 200, 200))),
        ],
    )
    assert response.status_code == 201, response.text
    assert len(response.json()) == 5

    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert job["id"] == job_id
    assert {d["category"] for d in job["documents"]} == {
        "emirates_id",
        "driving_licence",
        "mulkiya_front",
        "mulkiya_back",
        "other",
    }


def test_add_documents_preserves_job_id(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    first = _upload(
        client,
        auth_headers,
        job_id,
        [("eid.png", "emirates_id", _png_bytes())],
    )
    assert first.status_code == 201

    second = _upload(
        client,
        auth_headers,
        job_id,
        [("licence.png", "driving_licence", _png_bytes((190, 210, 190)))],
    )
    assert second.status_code == 201
    assert all(doc["job_id"] == job_id for doc in second.json())

    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert job["id"] == job_id
    assert len(job["documents"]) == 2


def test_reject_duplicate_document(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]
    content = _png_bytes((180, 180, 180))

    first = _upload(
        client, auth_headers, job_id, [("eid.png", "emirates_id", content)]
    )
    assert first.status_code == 201

    duplicate = _upload(
        client, auth_headers, job_id, [("eid.png", "emirates_id", content)]
    )
    assert duplicate.status_code == 409
    assert "already on this job" in duplicate.json()["detail"]

    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert len(job["documents"]) == 1


def test_extraction_marked_stale_but_preserved(
    client: TestClient,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import get_settings

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o-mini")
    get_settings.cache_clear()

    def fake_extractor(document, images, settings):
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=OptionalText(value="Sara Ahmed"),
                emirates_id_number=OptionalText(value="784-1111-2222222-3"),
            )
        return DocumentVisionExtraction()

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
            [("eid.png", "emirates_id", _png_bytes((170, 170, 210)))],
        ).status_code
        == 201
    )

    extracted = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert extracted.status_code == 200, extracted.text
    body = extracted.json()
    assert body["status"] == "review"
    assert body["extraction_stale"] is False
    assert body["extraction"]["customer"]["name_en"] == "Sara Ahmed"
    previous_payload_name = body["extraction"]["customer"]["name_en"]

    added = _upload(
        client,
        auth_headers,
        job_id,
        [("licence.png", "driving_licence", _png_bytes((170, 210, 170)))],
    )
    assert added.status_code == 201

    stale_job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    assert stale_job["id"] == job_id
    assert len(stale_job["documents"]) == 2
    assert stale_job["extraction_stale"] is True
    assert stale_job["extraction"] is not None
    assert stale_job["extraction"]["customer"]["name_en"] == previous_payload_name

    refreshed = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers)
    assert refreshed.status_code == 200
    assert refreshed.json()["extraction_stale"] is False
    get_settings.cache_clear()
