"""Regression: licence Traffic Code vs Mulkiya T.C., reject contact/authority lookalikes."""

from __future__ import annotations

from app.automation.base import resolve_mapping_value
from app.automation.fidelity_united import FIDELITY_FIELD_MAPPINGS
from app.automation.schemas import FieldMappingDefinition, MappingSection, MappingVerification
from app.automation.sukoon import SUKOON_FIELD_MAPPINGS
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.review_schema import ReviewPayload
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    SYSTEM_PROMPT,
    _category_extraction_instructions,
    coerce_category_identifier_fields,
    finalize_document_extraction,
    merge_document_extracted,
    sanitize_identifier_lookalikes,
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


def test_schema_and_prompt_versions_distinguish_licence_and_vehicle_tc():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    assert "licence_traffic_code" in SYSTEM_PROMPT
    assert "helpline" in SYSTEM_PROMPT.lower() or "800" in SYSTEM_PROMPT

    props = DocumentVisionExtraction.model_json_schema()["properties"]
    assert "licence_traffic_code" in props
    assert "Driving Licence" in props["licence_traffic_code"]["description"]
    assert "800" in props["traffic_file_number"]["description"]
    assert "Licensing Authority" in props["plate_number"]["description"]

    dl_hint = _category_extraction_instructions(DocumentCategory.driving_licence)
    assert "licence_traffic_code" in dl_hint
    mulkiya_hint = _category_extraction_instructions(DocumentCategory.mulkiya)
    assert "800" in mulkiya_hint
    assert "licence_traffic_code null" in mulkiya_hint or "licence_traffic_code" in mulkiya_hint


def test_observed_job_layout_keeps_licence_tc_and_rejects_rta_helpline():
    """
    Observed failure: DL back Traffic Code No. ignored; Mulkiya 800 helpline
    and licensing-authority code became traffic_file_number / plate_number.
    """
    dl_front = _doc("dl-front", DocumentCategory.driving_licence)
    dl_back = _doc("dl-back", DocumentCategory.driving_licence)
    mulkiya = _doc("mulkiya-back", DocumentCategory.mulkiya)

    result = merge_document_extracted(
        per_document=[
            (
                dl_front,
                finalize_document_extraction(
                    DocumentCategory.driving_licence,
                    DocumentVisionExtraction(
                        licence_number=OptionalText(value="963677"),
                        name_en=OptionalText(value="Aboozar Asadollah Karimi"),
                    ),
                ),
            ),
            (
                dl_back,
                # Model historically wrote Traffic Code into traffic_file_number
                finalize_document_extraction(
                    DocumentCategory.driving_licence,
                    DocumentVisionExtraction(
                        traffic_file_number=OptionalText(value="11096396"),
                    ),
                ),
            ),
            (
                mulkiya,
                finalize_document_extraction(
                    DocumentCategory.mulkiya,
                    DocumentVisionExtraction(
                        traffic_file_number=OptionalText(value="8009090"),
                        plate_number=OptionalText(value="A119718"),
                        chassis_number=OptionalText(value="JTHHP5AY9RA108526"),
                        vehicle_make=OptionalText(value="LEXUS"),
                        vehicle_model=OptionalText(value="LC 500"),
                        manufacturing_year=OptionalText(value="2024"),
                    ),
                ),
            ),
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}

    assert by_field["licence_traffic_code"].value == "11096396"
    assert by_field["licence_traffic_code"].source_category == DocumentCategory.driving_licence
    assert by_field["traffic_file_number"].value is None
    assert by_field["traffic_file_number"].issue == "missing"
    assert result.vehicle.traffic_file_number is None
    assert result.driving_licence.licence_traffic_code == "11096396"
    assert result.vehicle.chassis_number == "JTHHP5AY9RA108526"
    # Helpline must never survive; authority-as-plate relies on prompt + re-extract
    assert "8009090" not in {
        (f.value or "") for f in result.fields if f.field == "traffic_file_number"
    }


def test_sanitize_rejects_service_helpline_and_rta_authority_as_plate():
    cleaned = sanitize_identifier_lookalikes(
        DocumentVisionExtraction(
            traffic_file_number=OptionalText(value="8009090"),
            plate_number=OptionalText(value="rta10414"),
        )
    )
    assert cleaned.traffic_file_number.value is None
    assert cleaned.plate_number.value is None

    kept = sanitize_identifier_lookalikes(
        DocumentVisionExtraction(
            traffic_file_number=OptionalText(value="115003681"),
            plate_number=OptionalText(value="12345"),
        )
    )
    assert kept.traffic_file_number.value == "115003681"
    assert kept.plate_number.value == "12345"


def test_mulkiya_labelled_tc_still_wins_over_licence_for_vehicle_field():
    dl = _doc("dl", DocumentCategory.driving_licence)
    mulkiya = _doc("mk", DocumentCategory.mulkiya)
    result = merge_document_extracted(
        per_document=[
            (
                dl,
                finalize_document_extraction(
                    DocumentCategory.driving_licence,
                    DocumentVisionExtraction(
                        licence_traffic_code=OptionalText(value="11096396"),
                    ),
                ),
            ),
            (
                mulkiya,
                finalize_document_extraction(
                    DocumentCategory.mulkiya,
                    DocumentVisionExtraction(
                        traffic_file_number=OptionalText(value="115003681"),
                        plate_number=OptionalText(value="55443"),
                    ),
                ),
            ),
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["licence_traffic_code"].value == "11096396"
    assert by_field["traffic_file_number"].value == "115003681"
    assert by_field["traffic_file_number"].source_category in {
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    }
    assert by_field["plate_number"].value == "55443"
    # Separate fields — not a traffic_file_number conflict
    assert all(
        i.field != "traffic_file_number" or i.kind != "conflict" for i in result.issues
    )


def test_two_mulkiya_tc_values_resolve_to_first_page():
    a = _doc("a", DocumentCategory.mulkiya)
    b = _doc("b", DocumentCategory.mulkiya)
    result = merge_document_extracted(
        per_document=[
            (
                a,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="115003681"),
                ),
            ),
            (
                b,
                DocumentVisionExtraction(
                    traffic_file_number=OptionalText(value="99887766"),
                ),
            ),
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["traffic_file_number"].issue == "none"
    assert by_field["traffic_file_number"].value == "115003681"


def test_vehicle_info_only_mulkiya_side_leaves_plate_and_tc_missing_when_model_null():
    """Alternate layout: vehicle-spec side with no plate/TC labels."""
    mulkiya = _doc("veh-info", DocumentCategory.mulkiya)
    result = merge_document_extracted(
        per_document=[
            (
                mulkiya,
                finalize_document_extraction(
                    DocumentCategory.mulkiya,
                    DocumentVisionExtraction(
                        chassis_number=OptionalText(value="JTHHP5AY9RA108526"),
                        vehicle_make=OptionalText(value="LEXUS"),
                        vehicle_model=OptionalText(value="LC 500"),
                        manufacturing_year=OptionalText(value="2024"),
                        traffic_file_number=OptionalText(value=None),
                        plate_number=OptionalText(value=None),
                    ),
                ),
            )
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["traffic_file_number"].value is None
    assert by_field["plate_number"].value is None
    assert by_field["chassis_number"].value == "JTHHP5AY9RA108526"


def test_coerce_moves_dl_traffic_file_into_licence_traffic_code():
    raw = DocumentVisionExtraction(
        traffic_file_number=OptionalText(value="11096396"),
        licence_traffic_code=OptionalText(value=None),
    )
    coerced = coerce_category_identifier_fields(
        DocumentCategory.driving_licence, raw
    )
    assert coerced.licence_traffic_code.value == "11096396"
    assert coerced.traffic_file_number.value is None


def test_insurer_traffic_file_fallback_uses_licence_code_when_vehicle_tc_missing():
    payload = ReviewPayload.model_validate(
        {
            "customer": {},
            "driving_licence": {"licence_traffic_code": "11096396"},
            "vehicle": {"traffic_file_number": None},
            "additional": {},
        }
    )
    for mappings in (FIDELITY_FIELD_MAPPINGS, SUKOON_FIELD_MAPPINGS):
        definition = next(
            m for m in mappings if m.case_field == "vehicle.traffic_file_number"
        )
        assert "driving_licence.licence_traffic_code" in definition.fallback_case_fields
        value, source = resolve_mapping_value(payload, definition)
        assert value == "11096396"
        assert source == "driving_licence.licence_traffic_code"

    # Primary Mulkiya TC wins when present
    with_vehicle = ReviewPayload.model_validate(
        {
            "customer": {},
            "driving_licence": {"licence_traffic_code": "11096396"},
            "vehicle": {"traffic_file_number": "115003681"},
            "additional": {},
        }
    )
    definition = next(
        m
        for m in FIDELITY_FIELD_MAPPINGS
        if m.case_field == "vehicle.traffic_file_number"
    )
    value, source = resolve_mapping_value(with_vehicle, definition)
    assert value == "115003681"
    assert source == "vehicle.traffic_file_number"


def test_fallback_not_applied_without_insurer_opt_in():
    payload = ReviewPayload.model_validate(
        {
            "customer": {},
            "driving_licence": {"licence_traffic_code": "11096396"},
            "vehicle": {},
            "additional": {},
        }
    )
    plain = FieldMappingDefinition(
        mapping_id="test.tc",
        section=MappingSection.vehicle,
        case_field="vehicle.traffic_file_number",
        portal_field_intent="Traffic file",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    )
    value, source = resolve_mapping_value(payload, plain)
    assert value is None
    assert source is None
