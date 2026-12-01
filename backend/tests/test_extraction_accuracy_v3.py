from __future__ import annotations

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    SYSTEM_PROMPT,
    merge_document_extracted,
    normalize_extraction_dates,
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


def test_prompt_schema_version_3_arabic_and_identifier_rules():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    assert "lookalike" in SYSTEM_PROMPT.lower() or "خ vs ح" in SYSTEM_PROMPT
    assert "Never add, remove" in SYSTEM_PROMPT or "never add, remove" in SYSTEM_PROMPT.lower()
    assert "licence_place_of_issue" in SYSTEM_PROMPT

    schema = DocumentVisionExtraction.model_json_schema()
    props = schema["properties"]
    assert "lookalike" in props["name_ar"]["description"].lower() or "خ" in props["name_ar"]["description"]
    assert "exact digit" in props["traffic_file_number"]["description"].lower() or (
        "Never add" in props["traffic_file_number"]["description"]
    )
    assert "licence_place_of_issue" in props
    assert "city or emirate" in props["licence_place_of_issue"]["description"].lower() or (
        "Abu Dhabi" in props["licence_place_of_issue"]["description"]
    )


def test_arabic_name_not_silently_corrected_by_normalization():
    """Normalization must not alter Arabic letters (regression for خ vs ح)."""
    original = "اخلاص محمد خان"
    near_miss = "احلاص محمد خان"
    parsed = DocumentVisionExtraction(name_ar=OptionalText(value=original))
    out = normalize_extraction_dates(parsed)
    assert out.name_ar.value == original
    assert out.name_ar.value != near_miss


def test_identifier_digits_unchanged_by_date_normalization():
    tc = "1150003681"
    wrong = "11500003681"
    parsed = DocumentVisionExtraction(
        traffic_file_number=OptionalText(value=tc),
        plate_number=OptionalText(value="12345"),
        registration_date=OptionalText(value="15/03/2020"),
    )
    out = normalize_extraction_dates(parsed)
    assert out.traffic_file_number.value == tc
    assert out.traffic_file_number.value != wrong
    assert out.plate_number.value == "12345"
    assert out.registration_date.value == "2020-03-15"


def test_place_authority_country_do_not_conflict_when_separated():
    licence = _doc("doc-lic", DocumentCategory.driving_licence)
    extraction = DocumentVisionExtraction(
        licence_number=OptionalText(value="DL123"),
        licence_place_of_issue=OptionalText(value="Abu Dhabi"),
        licence_issuing_authority=OptionalText(value=None),
        name_en=OptionalText(value="Test Person"),
    )
    result = merge_document_extracted(
        per_document=[(licence, extraction)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["licence_place_of_issue"].value == "Abu Dhabi"
    assert by_field["licence_place_of_issue"].issue == "none"
    # Issuing authority is filled from place of issue as a fallback.
    assert by_field["licence_issuing_authority"].value == "Abu Dhabi"
    assert by_field["licence_issuing_authority"].issue == "none"
    assert not any(
        i.kind == "conflict" and i.field.startswith("licence_") for i in result.issues
    )


def test_merge_missing_on_one_doc_does_not_conflict_or_poison_clear_value():
    front = _doc("doc-front", DocumentCategory.mulkiya_front)
    back = _doc("doc-back", DocumentCategory.mulkiya_back)

    front_ex = DocumentVisionExtraction(
        chassis_number=OptionalText(value=None, uncertain=True),
        vehicle_make=OptionalText(value=None, uncertain=True),
        vehicle_model=OptionalText(value=None),
        manufacturing_year=OptionalText(value=None),
        plate_number=OptionalText(value="12345"),
    )
    back_ex = DocumentVisionExtraction(
        chassis_number=OptionalText(value="CHS123", uncertain=False),
        vehicle_make=OptionalText(value="Toyota", uncertain=False),
        vehicle_model=OptionalText(value="Camry", uncertain=False),
        manufacturing_year=OptionalText(value="2020", uncertain=False),
        plate_number=OptionalText(value="12345"),
    )

    result = merge_document_extracted(
        per_document=[(front, front_ex), (back, back_ex)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}
    for field in (
        "chassis_number",
        "vehicle_make",
        "vehicle_model",
        "manufacturing_year",
    ):
        assert by_field[field].issue == "none", field
        assert by_field[field].reason == "ok", field
        assert by_field[field].value is not None, field
        assert by_field[field].source_document_id == "doc-back", field


def test_merge_keeps_uncertain_only_readings_without_flagging():
    front = _doc("doc-front", DocumentCategory.mulkiya_front)
    extraction = DocumentVisionExtraction(
        chassis_number=OptionalText(value="CHS???", uncertain=True),
        vehicle_make=OptionalText(value="Toy", uncertain=True),
    )
    result = merge_document_extracted(
        per_document=[(front, extraction)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}
    # Uncertain readings are kept as values; they are never flagged for review.
    assert by_field["chassis_number"].issue == "none"
    assert by_field["chassis_number"].value == "CHS???"
    assert by_field["vehicle_make"].issue == "none"
    assert by_field["vehicle_make"].value == "Toy"


def test_clear_value_wins_over_same_value_marked_uncertain_on_other_doc():
    front = _doc("doc-front", DocumentCategory.mulkiya_front)
    back = _doc("doc-back", DocumentCategory.mulkiya_back)
    front_ex = DocumentVisionExtraction(
        vehicle_make=OptionalText(value="Toyota", uncertain=True),
    )
    back_ex = DocumentVisionExtraction(
        vehicle_make=OptionalText(value="Toyota", uncertain=False),
    )
    result = merge_document_extracted(
        per_document=[(front, front_ex), (back, back_ex)],
        model_name="gpt-4o-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["vehicle_make"].issue == "none"
    assert by_field["vehicle_make"].value == "Toyota"
    assert by_field["vehicle_make"].source_document_id == "doc-back"
