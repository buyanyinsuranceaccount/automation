"""Phase A/B: owner, plate_raw split, years_without_claim, Fidelity mappings."""

from __future__ import annotations

from app.automation.base import resolve_mapping_value
from app.automation.fidelity_united import (
    FIDELITY_FIELD_MAPPINGS,
    FIDELITY_WORKFLOW_STAGES,
    FidelityUnitedAdapter,
)
from app.automation.schemas import QuotationOutcome
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.review_schema import ReviewPayload, payload_from_extraction
from app.services.extract import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    apply_plate_raw_and_split,
    finalize_document_extraction,
    merge_document_extracted,
    suggest_plate_split,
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


def test_extraction_versions_bumped_for_owner_and_plate_raw():
    assert EXTRACTION_PROMPT_VERSION == "7"
    assert EXTRACTION_SCHEMA_VERSION == "7"
    props = DocumentVisionExtraction.model_json_schema()["properties"]
    assert "vehicle_owner" in props
    assert "plate_raw" in props
    assert "registration_place" in props


def test_suggest_plate_split_t_slash_number():
    assert suggest_plate_split("T/62072") == ("T", "62072")
    assert suggest_plate_split("A-12345") == ("A", "12345")
    assert suggest_plate_split("62072") == (None, None)
    assert suggest_plate_split("A119718") == (None, None)
    assert suggest_plate_split(None) == (None, None)


def test_apply_plate_raw_preserves_combined_and_fills_parts():
    out = apply_plate_raw_and_split(
        DocumentVisionExtraction(
            plate_number=OptionalText(value="T/62072"),
        )
    )
    assert out.plate_raw.value == "T/62072"
    assert out.plate_code.value == "T"
    assert out.plate_number.value == "62072"


def test_merge_vehicle_owner_and_plate_from_mulkiya():
    mulkiya = _doc("mk", DocumentCategory.mulkiya)
    result = merge_document_extracted(
        per_document=[
            (
                mulkiya,
                finalize_document_extraction(
                    DocumentCategory.mulkiya,
                    DocumentVisionExtraction(
                        vehicle_owner=OptionalText(value="Owner Person"),
                        plate_number=OptionalText(value="T/62072"),
                        registration_place=OptionalText(value="Dubai"),
                        traffic_file_number=OptionalText(value="115003681"),
                        chassis_number=OptionalText(value="CHS123"),
                    ),
                ),
            )
        ],
        model_name="gpt-5.4-mini",
    )
    by_field = {f.field: f for f in result.fields}
    assert by_field["vehicle_owner"].value == "Owner Person"
    assert by_field["plate_raw"].value == "T/62072"
    assert by_field["plate_code"].value == "T"
    assert by_field["plate_number"].value == "62072"
    assert by_field["registration_place"].value == "Dubai"
    payload = payload_from_extraction(result)
    assert payload.additional.registration_region == "Dubai"


def test_years_without_claim_on_additional_schema():
    payload = ReviewPayload.model_validate(
        {
            "customer": {},
            "driving_licence": {},
            "vehicle": {},
            "additional": {"years_without_claim": "3"},
        }
    )
    assert payload.additional.years_without_claim == "3"


def test_fidelity_assured_prefers_owner_with_name_fallback():
    assured = next(m for m in FIDELITY_FIELD_MAPPINGS if m.mapping_id == "fu.customer.assured_name")
    assert assured.case_field == "vehicle.vehicle_owner"
    assert "customer.name_en" in assured.fallback_case_fields

    with_owner = ReviewPayload.model_validate(
        {
            "customer": {"name_en": "ID Name"},
            "driving_licence": {},
            "vehicle": {"vehicle_owner": "Mulkiya Owner"},
            "additional": {},
        }
    )
    value, source = resolve_mapping_value(with_owner, assured)
    assert value == "Mulkiya Owner"
    assert source == "vehicle.vehicle_owner"

    fallback = ReviewPayload.model_validate(
        {
            "customer": {"name_en": "ID Name"},
            "driving_licence": {},
            "vehicle": {},
            "additional": {},
        }
    )
    value, source = resolve_mapping_value(fallback, assured)
    assert value == "ID Name"
    assert source == "customer.name_en"


def test_fidelity_maps_gender_years_plate_and_workflow_stages():
    ids = {m.mapping_id for m in FIDELITY_FIELD_MAPPINGS}
    assert "fu.customer.gender" in ids
    assert "fu.declarations.years_without_claim" in ids
    assert "fu.vehicle.plate_raw" in ids
    plate_code = next(m for m in FIDELITY_FIELD_MAPPINGS if m.mapping_id == "fu.vehicle.plate_code")
    assert plate_code.required_for_live is True
    assert "submit_quotation" in FIDELITY_WORKFLOW_STAGES
    assert "motor_quotation_pdf" in FIDELITY_WORKFLOW_STAGES
    assert FIDELITY_WORKFLOW_STAGES.index("submit_quotation") < FIDELITY_WORKFLOW_STAGES.index(
        "summary"
    )

    adapter = FidelityUnitedAdapter()
    assert adapter.workflow_stages() == list(FIDELITY_WORKFLOW_STAGES)
    assert QuotationOutcome.quotation_submitted.value == "quotation_submitted"
    assert QuotationOutcome.policy_issued.value == "policy_issued"
    assert QuotationOutcome.referred.value == "referred"
    assert QuotationOutcome.payment_required.value == "payment_required"


def test_fidelity_dry_run_warns_on_assured_fallback_and_exposes_stages():
    adapter = FidelityUnitedAdapter()
    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Sara Ahmed",
                "emirates_id_number": "784-1111-2222222-3",
                "date_of_birth": "1990-01-15",
                "nationality": "ARE",
            },
            "driving_licence": {"licence_number": "DL123"},
            "vehicle": {
                "plate_raw": "T/62072",
                "chassis_number": "CHS123",
                "traffic_file_number": "115003681",
            },
            "additional": {
                "phone": "0500000000",
                "registration_region": "Dubai",
                "years_without_claim": "2",
                "coverage_preference": "Motor Third Party Liability",
            },
        }
    )
    result = adapter.validate_pre_submission(
        job_id="job-1",
        payload=payload,
        review_confirmed=True,
    )
    assert result.workflow_stages == list(FIDELITY_WORKFLOW_STAGES)
    assert any("vehicle.vehicle_owner" in w for w in result.warnings)
    assert any("plate_raw" in w for w in result.warnings)
    assert result.quotation is None
    assert result.browser_automation_implemented is False
