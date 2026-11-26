from fastapi.testclient import TestClient


def test_create_job_requires_auth(client: TestClient) -> None:
    response = client.post("/api/jobs", json={})
    assert response.status_code == 401


def test_create_job(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/api/jobs",
        json={"notes": "Phase 1 test job"},
        headers=auth_headers,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["id"]
    assert body["status"] == "created"
    assert body["documents"] == []
    assert body["notes"] == "Phase 1 test job"


def test_upload_documents(client: TestClient, auth_headers: dict[str, str]) -> None:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    # Include categories as multipart fields alongside files (httpx-compatible)
    response = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=[
            ("files", ("emirates-id.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png")),
            ("files", ("mulkiya-front.pdf", b"%PDF-1.4 test", "application/pdf")),
            ("categories", (None, "emirates_id")),
            ("categories", (None, "mulkiya_front")),
        ],
    )
    assert response.status_code == 201, response.text
    docs = response.json()
    assert len(docs) == 2
    assert {d["category"] for d in docs} == {"emirates_id", "mulkiya_front"}
    assert all(d["size_bytes"] > 0 for d in docs)

    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers)
    assert job.status_code == 200
    assert job.json()["status"] == "uploaded"
    assert len(job.json()["documents"]) == 2


def test_reject_invalid_file_type(client: TestClient, auth_headers: dict[str, str]) -> None:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    response = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=[
            ("files", ("notes.txt", b"hello", "text/plain")),
            ("categories", (None, "other")),
        ],
    )
    assert response.status_code == 400
    assert "Unsupported file type" in response.json()["detail"]


def test_reject_invalid_category(client: TestClient, auth_headers: dict[str, str]) -> None:
    create = client.post("/api/jobs", json={}, headers=auth_headers)
    job_id = create.json()["id"]

    response = client.post(
        f"/api/jobs/{job_id}/documents",
        headers=auth_headers,
        files=[
            ("files", ("id.png", b"\x89PNG" + b"0" * 32, "image/png")),
            ("categories", (None, "passport")),
        ],
    )
    assert response.status_code == 400
    assert "Invalid document category" in response.json()["detail"]
