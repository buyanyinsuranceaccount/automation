from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from app.config import Settings
from app.models import DocumentCategory

ALLOWED_CONTENT_TYPES: dict[str, set[str]] = {
    "application/pdf": {".pdf"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "image/webp": {".webp"},
    "image/tiff": {".tif", ".tiff"},
}

ALLOWED_EXTENSIONS = {ext for exts in ALLOWED_CONTENT_TYPES.values() for ext in exts}


def parse_category(value: str) -> DocumentCategory:
    try:
        return DocumentCategory(value)
    except ValueError as exc:
        allowed = ", ".join(c.value for c in DocumentCategory)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid document category '{value}'. Allowed: {allowed}",
        ) from exc


def _extension_for(filename: str, content_type: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix in ALLOWED_EXTENSIONS:
        return suffix
    # Fall back to content-type mapping
    for mime, exts in ALLOWED_CONTENT_TYPES.items():
        if content_type == mime:
            return sorted(exts)[0]
    return ".bin"


async def save_upload(
    *,
    job_id: str,
    upload: UploadFile,
    category: DocumentCategory,
    settings: Settings,
) -> tuple[str, str, str, int, str]:
    """
    Persist an uploaded file under DATA_DIR/uploads/{job_id}/{uuid}{ext}.

    Returns:
        original_filename, stored_filename, relative_path, size_bytes, content_type, content_sha256
    """
    original_filename = (upload.filename or "upload").strip() or "upload"
    content_type = (upload.content_type or "").lower().strip()

    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Unsupported file type. Allowed: PDF, JPEG, PNG, WEBP, TIFF "
                f"(received content-type: {content_type or 'unknown'})"
            ),
        )

    suffix = Path(original_filename).suffix.lower()
    if suffix and suffix not in ALLOWED_CONTENT_TYPES[content_type]:
        # Allow missing/odd extensions if MIME is valid; otherwise reject mismatch
        if suffix not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported file extension '{suffix}'",
            )

    data = await upload.read()
    size = len(data)
    if size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file uploads are not allowed",
        )
    if size > settings.max_upload_bytes:
        max_mb = settings.max_upload_bytes / (1024 * 1024)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File exceeds maximum size of {max_mb:.0f} MB",
        )

    ext = _extension_for(original_filename, content_type)
    stored_filename = f"{uuid.uuid4().hex}{ext}"
    relative_path = f"uploads/{job_id}/{stored_filename}"
    absolute_path = settings.data_dir / relative_path
    absolute_path.parent.mkdir(parents=True, exist_ok=True)
    absolute_path.write_bytes(data)
    content_sha256 = hashlib.sha256(data).hexdigest()

    # Do not log original names with PII patterns; callers should avoid logging paths with customer data
    return (
        original_filename,
        stored_filename,
        relative_path,
        size,
        content_type,
        content_sha256,
    )
