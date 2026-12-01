"""Emirates ID Sex/Gender OCR → additional.gender prefill."""

from __future__ import annotations

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.review_schema import (
    ReviewPayload,
    apply_gender_suggestion,
    payload_from_extraction,
)
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    SYSTEM_PROMPT,
    _category_extraction_instructions,
    finalize_document_extraction,
    merge_document_extracted,
    normalize_gender_value,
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


def test_schema_version_and_prompt_include_gender():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    assert "Sex" in SYSTEM_PROMPT or "gender" in SYSTEM_PROMPT.lower()
    props = DocumentVisionExtraction.model_json_schema()["properties"]
    assert "gender" in props
    assert "Never infer" in props["gender"]["description"]
    eid_hint = _category_extraction_instructions(DocumentCategory.emirates_id)
    assert "gender" in eid_hint
    assert "Never infer" in eid_hint


def test_normalize_gender_value_accepts_printed_markers_only():
    assert normalize_gender_value("M") == "male"
    assert normalize_gender_value("F") == "female"
    assert normalize_gender_value("Male") == "male"
    assert normalize_gender_value("أنثى") == "female"
    assert normalize_gender_value("ذكر") == "male"
    assert normalize_gender_value("Aboozar") is None
    assert normalize_gender_value("Iran") is None
    assert normalize_gender_value(None) is None


def test_finalize_clears_uncertain_or_ambiguous_gender():
    cleared = finalize_document_extraction(
        DocumentCategory.emirates_id,
        DocumentVisionExtraction(gender=OptionalText(value="M", uncertain=True)),
    )
    assert cleared.gender.value is None

    bad = finalize_document_extraction(
        DocumentCategory.emirates_id,
        DocumentVisionExtraction(gender=OptionalText(value="probably male")),
    )
    assert bad.gender.value is None

    ok = finalize_document_extraction(
        DocumentCategory.emirates_id,
        DocumentVisionExtraction(gender=OptionalText(value="M")),
    )
    assert ok.gender.value == "male"


def test_merge_extracts_gender_from_emirates_id_only():
    eid = _doc("eid", DocumentCategory.emirates_id)
    licence = _doc("lic", DocumentCategory.driving_licence)
    result = merge_document_extracted(
        per_document=[
            (
                eid,
                finalize_document_extraction(
                    DocumentCategory.emirates_id,
                    DocumentVisionExtraction(
                        emirates_id_number=OptionalText(value="784-1987-8352649-8"),
                        gender=OptionalText(value="M"),
                    ),
                ),
            ),
            (
                licence,
                finalize_document_extraction(
                    DocumentCategory.driving_licence,
                    DocumentVisionExtraction(
                        # Should be ignored for gender (not in DL field map)
                        gender=OptionalText(value="F"),
                        licence_number=OptionalText(value="963677"),
                    ),
                ),
            ),
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["gender"].value == "male"
    assert by_field["gender"].source_category == DocumentCategory.emirates_id
    assert by_field["gender"].issue == "none"
    assert result.customer.gender == "male"


def test_payload_prefills_additional_gender_when_empty():
    eid = _doc("eid", DocumentCategory.emirates_id)
    extraction = merge_document_extracted(
        per_document=[
            (
                eid,
                finalize_document_extraction(
                    DocumentCategory.emirates_id,
                    DocumentVisionExtraction(gender=OptionalText(value="F")),
                ),
            )
        ],
        model_name="gpt-5.4-mini",
    )
    payload = payload_from_extraction(extraction)
    assert payload.customer.gender == "female"
    assert payload.additional.gender == "female"


def test_manual_additional_gender_not_overwritten():
    payload = ReviewPayload.model_validate(
        {
            "customer": {"gender": "male"},
            "driving_licence": {},
            "vehicle": {},
            "additional": {"gender": "female"},
        }
    )
    apply_gender_suggestion(payload)
    assert payload.additional.gender == "female"


def test_blank_when_no_reliable_gender():
    eid = _doc("eid", DocumentCategory.emirates_id)
    extraction = merge_document_extracted(
        per_document=[
            (
                eid,
                finalize_document_extraction(
                    DocumentCategory.emirates_id,
                    DocumentVisionExtraction(gender=OptionalText(value=None)),
                ),
            )
        ],
        model_name="gpt-5.4-mini",
    )
    payload = payload_from_extraction(extraction)
    assert payload.customer.gender is None
    assert payload.additional.gender is None


def test_gender_disagreement_between_emirates_id_pages_uses_first_page():
    a = _doc("a", DocumentCategory.emirates_id)
    b = _doc("b", DocumentCategory.emirates_id)
    result = merge_document_extracted(
        per_document=[
            (
                a,
                DocumentVisionExtraction(gender=OptionalText(value="male")),
            ),
            (
                b,
                DocumentVisionExtraction(gender=OptionalText(value="female")),
            ),
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    # Disagreement is resolved by source order, never blocked.
    assert by_field["gender"].issue == "none"
    assert by_field["gender"].value == "male"
    assert not [i for i in result.issues if i.kind == "conflict"]
