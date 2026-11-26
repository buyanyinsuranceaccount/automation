"""Prepare uploaded documents as vision model image inputs."""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from pathlib import Path

import fitz
from fastapi import HTTPException, status
from PIL import Image

from app.config import Settings

logger = logging.getLogger(__name__)

CONVERTIBLE_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/tiff",
}


@dataclass(frozen=True)
class VisionImage:
    media_type: str  # image/png or image/jpeg
    data: bytes
    page_index: int  # 0-based
    page_count: int

    @property
    def data_url(self) -> str:
        b64 = base64.standard_b64encode(self.data).decode("ascii")
        return f"data:{self.media_type};base64,{b64}"


def _png_bytes_from_pil(image: Image.Image) -> bytes:
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _load_raster_as_png(path: Path) -> bytes:
    try:
        with Image.open(path) as image:
            image.load()
            return _png_bytes_from_pil(image)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded image could not be read",
        ) from exc


def prepare_vision_images(
    *,
    absolute_path: Path,
    content_type: str,
    settings: Settings,
) -> list[VisionImage]:
    """
    Convert a stored document into one or more images for the vision model.

    PDF pages are all converted; if page count exceeds the configured max,
    extraction fails with a clear error (pages are never silently dropped).
    """
    content_type = (content_type or "").lower().strip()
    if not absolute_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored document file is missing",
        )

    suffix = absolute_path.suffix.lower()
    if content_type == "application/pdf" or suffix == ".pdf":
        return _pdf_to_images(absolute_path, settings)

    if content_type in CONVERTIBLE_IMAGE_TYPES or suffix in {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".tif",
        ".tiff",
    }:
        png = _load_raster_as_png(absolute_path)
        return [VisionImage(media_type="image/png", data=png, page_index=0, page_count=1)]

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            "Document type is not supported for extraction. "
            "Use JPEG, PNG, or PDF."
        ),
    )


def _pdf_to_images(path: Path, settings: Settings) -> list[VisionImage]:
    try:
        pdf = fitz.open(path)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="PDF could not be opened for extraction",
        ) from exc

    try:
        page_count = pdf.page_count
        if page_count < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PDF has no pages",
            )
        if page_count > settings.openai_max_pdf_pages:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"PDF has {page_count} pages; maximum allowed for extraction is "
                    f"{settings.openai_max_pdf_pages}. Split the document or increase "
                    "OPENAI_MAX_PDF_PAGES. Pages are not silently skipped."
                ),
            )

        images: list[VisionImage] = []
        matrix = fitz.Matrix(2, 2)
        for index in range(page_count):
            page = pdf.load_page(index)
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            png_bytes = pix.tobytes("png")
            images.append(
                VisionImage(
                    media_type="image/png",
                    data=png_bytes,
                    page_index=index,
                    page_count=page_count,
                )
            )
        return images
    finally:
        pdf.close()
