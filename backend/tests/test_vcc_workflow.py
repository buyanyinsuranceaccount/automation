"""Buy Insurance → VCC: OCR, review, API gating and (offline) automation helpers.

All values are synthetic. Nothing here touches the live Fidelity portal.
"""

from __future__ import annotations

import hashlib
import io
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.automation.fidelity.case_prep import (
    normalize_yes_no_choice,
    prepare_vcc_case_values,
)
from app.automation.fidelity.plan_catalog import (
    DEFAULT_FIDELITY_PLAN_KEY,
    resolve_plan_option,
)
from app.automation.fidelity.vcc_selectors import VCC_PORTAL_SELECTORS_VERIFIED
from app.automation.fidelity.vcc_workflow import (
    is_forbidden_vcc_control,
    parse_vcc_summary_text,
    vcc_live_blockers,
)
from app.automation.schemas import FidelityGenerateQuotationRequest
from app.config import get_settings
from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.insurance_types import (
    EMIRATES_TO_REGISTER_OPTIONS,
    missing_document_categories,
    normalize_emirate_option,
)
from app.models import DocumentCategory as DC
from app.models import Document, InsuranceType, ReviewStatus
from app.review_schema import ReviewPayload, validate_shared_schema
from app.services.extract import (
    build_extraction_cache_key,
    detect_evidenced_document_types,
    finalize_document_extraction,
    merge_document_extractions,
    normalize_vcc_extraction,
)

CARD = "12345678"
DECL_NO = "9876543210123"
CHASSIS = "ABCDE12345F6789012"


@pytest.fixture(autouse=True)
def _skip_document_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The required-document gate has its own tests (test_required_documents.py)."""
    import app.services.automation as automation_service

    monkeypatch.setattr(automation_service, "require_uploaded_documents", lambda job: None)


def _ot(value: str | None, uncertain: bool = False) -> OptionalText:
    return OptionalText(value=value, uncertain=uncertain)


def _vcc_extraction(**over) -> DocumentVisionExtraction:
    data = dict(
        vcc_card_number=_ot(CARD),
        vcc_certificate_date=_ot("26/02/2026"),
        vcc_declaration_number=_ot(f"{DECL_NO} - 11/02/2026"),
        vcc_customs_center=_ot("Dubai Customs"),
        vcc_vehicle_type=_ot("NISSAN - Magnite 1.0 CVT SV Cruise"),
        chassis_number=_ot(CHASSIS),
        vehicle_make=_ot("NISSAN"),
        vehicle_model=_ot("Magnite"),
        manufacturing_year=_ot("2026 - TWO ZERO TWO SIX"),
    )
    data.update(over)
    return DocumentVisionExtraction(**data)


# ---------------------------------------------------------------- OCR helpers


def test_declaration_date_is_the_header_date_per_client_rule() -> None:
    out = finalize_document_extraction(DC.vcc, _vcc_extraction())
    assert out.vcc_declaration_number.value == DECL_NO  # number only, date split off
    assert out.vcc_declaration_date.value == "2026-02-26"  # header Date (client rule)
    assert out.vcc_certificate_date.value == "2026-02-26"  # header kept separately
    assert out.vcc_card_number.value == CARD
    assert out.manufacturing_year.value == "2026"
    assert out.chassis_number.value == CHASSIS


def test_declaration_line_date_never_overrides_header_date() -> None:
    raw = _vcc_extraction(vcc_declaration_date=_ot("2026-02-11"))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2026-02-26"


def test_declaration_date_equal_to_header_is_kept_when_printed_on_declaration_row() -> None:
    raw = _vcc_extraction(
        vcc_declaration_number=_ot(DECL_NO),
        vcc_declaration_date=_ot("26/02/2026"),
    )
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2026-02-26"


def test_declaration_date_is_always_the_header_date() -> None:
    # Client rule: the header Date is the declaration date, even when the
    # Declaration No. row shows a different date.
    raw = _vcc_extraction(
        vcc_declaration_number=_ot(DECL_NO),
        vcc_declaration_date=_ot("01/01/2020"),
        vcc_certificate_date=_ot("18-NOV-2026"),
    )
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2026-11-18"


def test_header_only_card_uses_header_date() -> None:
    raw = _vcc_extraction(vcc_declaration_number=_ot(DECL_NO), vcc_certificate_date=_ot("21/02/2025"))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2025-02-21"


def test_declaration_date_printed_on_its_own_line_is_kept() -> None:
    raw = _vcc_extraction(
        vcc_declaration_number=_ot(DECL_NO),
        vcc_declaration_date=_ot("21/02/2025"),  # same as header; printed on the declaration row
        vcc_certificate_date=_ot("21/02/2025"),
    )
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2025-02-21"


def test_declaration_date_comes_from_header_when_no_line_date() -> None:
    raw = _vcc_extraction(vcc_declaration_number=_ot(DECL_NO))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_date.value == "2026-02-26"


def test_card_and_declaration_number_identical_digits_are_kept_unflagged() -> None:
    raw = _vcc_extraction(
        vcc_card_number=_ot(DECL_NO), vcc_declaration_number=_ot(DECL_NO)
    )
    out = normalize_vcc_extraction(raw)
    assert out.vcc_card_number.uncertain is False
    assert out.vcc_declaration_number.uncertain is False


def test_vcc_chassis_alone_does_not_register_a_mulkiya() -> None:
    detected = detect_evidenced_document_types(_vcc_extraction())
    assert DC.vcc in detected
    assert DC.mulkiya not in detected


def test_real_mulkiya_still_detected_with_vcc_evidence_present() -> None:
    raw = _vcc_extraction(plate_number=_ot("12345"))
    detected = detect_evidenced_document_types(raw)
    assert {DC.vcc, DC.mulkiya} <= set(detected)


def test_cache_key_for_existing_categories_is_unchanged_and_vcc_is_distinct() -> None:
    settings = get_settings()
    sha = "a" * 64
    for category in (DC.emirates_id, DC.driving_licence, DC.mulkiya):
        expected = hashlib.sha256(
            "|".join(
                [
                    sha,
                    "gpt-test",
                    "7",
                    "7",
                    str(settings.openai_max_pdf_pages),
                    category.value,
                ]
            ).encode("utf-8")
        ).hexdigest()
        assert (
            build_extraction_cache_key(
                content_sha256=sha,
                model_name="gpt-test",
                category=category,
                settings=settings,
            )
            == expected
        )
    vcc_key = build_extraction_cache_key(
        content_sha256=sha, model_name="gpt-test", category=DC.vcc, settings=settings
    )
    assert vcc_key not in {
        build_extraction_cache_key(
            content_sha256=sha, model_name="gpt-test", category=c, settings=settings
        )
        for c in (DC.emirates_id, DC.driving_licence, DC.mulkiya)
    }


def _doc(category: DC, doc_id: str) -> Document:
    return Document(
        id=doc_id,
        job_id="j",
        category=category,
        original_filename=f"{doc_id}.png",
        stored_filename=f"{doc_id}.png",
        relative_path=f"x/{doc_id}.png",
        content_type="image/png",
        size_bytes=1,
    )


def test_merge_keeps_card_number_declaration_and_dates_separate_with_provenance() -> None:
    parsed = finalize_document_extraction(DC.vcc, _vcc_extraction())
    result = merge_document_extractions(
        per_document=[(_doc(DC.vcc, "d1"), parsed)],
        model_name="m",
        insurance_type=InsuranceType.buy_vcc,
    )
    assert result.vcc.vcc_card_number == CARD
    assert result.vcc.vcc_declaration_number == DECL_NO
    assert result.vcc.vcc_declaration_date == "2026-02-26"  # header date (client rule)
    assert result.vcc.vcc_certificate_date == "2026-02-26"
    assert result.vehicle.chassis_number == CHASSIS
    prov = {f.field: f for f in result.fields}
    assert prov["vcc_card_number"].source_category == DC.vcc
    assert prov["chassis_number"].source_category == DC.vcc


def test_renewal_merge_has_no_vcc_fields_or_issues() -> None:
    eid = DocumentVisionExtraction(emirates_id_number=_ot("784-1111-2222222-3"))
    result = merge_document_extractions(
        per_document=[(_doc(DC.emirates_id, "e1"), eid)],
        model_name="m",
    )
    assert not any(f.field.startswith("vcc_") for f in result.fields)
    assert not any(i.field.startswith("vcc_") for i in result.issues)
    assert result.vcc.vcc_card_number is None


def test_vcc_vs_mulkiya_chassis_disagreement_uses_mulkiya_without_conflict() -> None:
    vcc = finalize_document_extraction(DC.vcc, _vcc_extraction())
    mulkiya = DocumentVisionExtraction(
        plate_number=_ot("12345"), chassis_number=_ot("ZZZZZ99999Z9999999")
    )
    result = merge_document_extractions(
        per_document=[
            (_doc(DC.vcc, "v1"), vcc),
            (_doc(DC.mulkiya, "m1"), mulkiya),
        ],
        model_name="m",
        insurance_type=InsuranceType.buy_vcc,
    )
    assert result.vehicle.chassis_number == "ZZZZZ99999Z9999999"
    assert not [i for i in result.issues if i.kind == "conflict"]


# ------------------------------------------------------------ insurance types


def test_required_documents_exclude_mulkiya_for_vcc() -> None:
    missing = missing_document_categories(InsuranceType.buy_vcc, {DC.emirates_id})
    assert set(missing) == {DC.driving_licence, DC.vcc}
    assert DC.mulkiya not in missing
    assert set(missing_document_categories(InsuranceType.renewal, set())) == {
        DC.emirates_id,
        DC.driving_licence,
        DC.mulkiya,
    }


def test_emirate_options_match_recording_and_normalize() -> None:
    assert "Dubai" in EMIRATES_TO_REGISTER_OPTIONS
    assert normalize_emirate_option("  dubai ") == "Dubai"
    assert normalize_emirate_option("DUBAI EMIRATE") is None
    assert normalize_emirate_option(None) is None


def _vcc_payload(**add) -> ReviewPayload:
    return ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Test Insured",
                "emirates_id_number": "784-1999-1234567-1",
                "date_of_birth": "1990-05-11",
                "nationality": "France",
                "gender": "female",
            },
            "driving_licence": {
                "licence_number": "DL1",
                "licence_traffic_code": "10704536",
                "licence_issue_date": "2015-09-29",
                "licence_place_of_issue": "Dubai",
            },
            "vehicle": {"chassis_number": CHASSIS},
            "vcc": {
                "vcc_card_number": CARD,
                "vcc_declaration_date": "2026-02-11",
                "vcc_certificate_date": "2026-02-26",
                "vcc_declaration_number": DECL_NO,
                "vcc_customs_center": "Dubai Customs",
                "vcc_importer_owner": "Some Trading LLC",
            },
            "additional": {
                "phone": "0551234567",
                "email": "ops@example.test",
                "gender": "female",
                "registration_region": "Dubai",
                "years_without_claim": "0",
                "vehicle_modifications": "no",
                "first_registration_date": "01/01/2026",
                "has_valid_insurance": "no",
                "previous_policy_type": "Motor Comprehensive",
                **add,
            },
        }
    )


def test_vcc_shared_schema_needs_no_plate_mulkiya_or_year() -> None:
    payload = _vcc_payload()
    assert payload.vehicle.plate_number is None
    assert payload.vehicle.manufacturing_year is None
    assert validate_shared_schema(payload, InsuranceType.buy_vcc) == []
    # The same payload is NOT valid for Renewal (plate/year required there).
    assert "plate_number" in validate_shared_schema(payload)


def test_vcc_requires_operator_selected_emirate() -> None:
    payload = _vcc_payload(registration_region=None)
    assert "emirates_to_register" in validate_shared_schema(
        payload, InsuranceType.buy_vcc
    )
    payload = _vcc_payload(registration_region="Not An Emirate")
    assert "emirates_to_register" in validate_shared_schema(
        payload, InsuranceType.buy_vcc
    )


def test_vcc_requires_declaration_date_and_card_number() -> None:
    payload = _vcc_payload()
    payload.vcc.vcc_declaration_date = None
    payload.vcc.vcc_card_number = None
    missing = validate_shared_schema(payload, InsuranceType.buy_vcc)
    assert {"vcc_declaration_date", "vcc_card_number"} <= set(missing)


# ---------------------------------------------------------------- case values


def test_prepare_vcc_case_values_maps_declaration_date_and_dubai_tcf() -> None:
    values = prepare_vcc_case_values(_vcc_payload())
    assert values.missing_required == []
    assert values.custom_card_number == CARD
    assert values.custom_card_date == "11/02/2026"  # Declaration Date, not 26/02
    assert values.customs_center == "Dubai Customs"
    assert values.emirates_to_register == "Dubai"
    assert values.needs_dubai_tcf is True
    assert values.dubai_tcf == "10704536"  # Driving Licence Traffic Code
    assert values.date_of_birth == "11/05/1990"
    assert values.chassis == CHASSIS
    # The VCC importer/owner (a company) is never the Assured Name.
    assert values.assured_name == "Test Insured"
    assert values.plate_number is None and values.plate_code is None


def test_non_dubai_emirate_does_not_need_tcf_or_make_model_year() -> None:
    payload = _vcc_payload(registration_region="Sharjah")
    payload.driving_licence.licence_traffic_code = None
    values = prepare_vcc_case_values(payload)
    assert values.needs_dubai_tcf is False
    assert values.missing_required == []  # make/model/year are not required


def test_dubai_without_licence_traffic_code_is_missing_never_substituted() -> None:
    payload = _vcc_payload()
    payload.driving_licence.licence_traffic_code = None
    payload.vehicle.traffic_file_number = "99999999"  # Mulkiya T.C. must not be used
    values = prepare_vcc_case_values(payload)
    assert "dubai_tcf" in values.missing_required
    assert values.dubai_tcf is None


def test_unreadable_declaration_date_is_missing_not_guessed() -> None:
    payload = _vcc_payload()
    payload.vcc.vcc_declaration_date = "sometime in Feb"
    values = prepare_vcc_case_values(payload)
    assert "declaration_date" in values.missing_required
    assert values.custom_card_date is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("yes", "Y"),
        ("Yes", "Y"),
        ("no", "N"),
        ("N", "N"),
        ("none", None),
        ("", None),
        (None, None),
        ("maybe", None),
    ],
)
def test_vehicle_modified_is_only_set_from_explicit_yes_no(raw, expected) -> None:
    assert normalize_yes_no_choice(raw) == expected
    values = prepare_vcc_case_values(_vcc_payload(vehicle_modifications=raw))
    assert values.vehicle_modified_choice == expected


# --------------------------------------------------------------- plan catalog


def test_vcc_plan_is_comprehensive_nhv_and_renewal_stays_tpl() -> None:
    assert DEFAULT_FIDELITY_PLAN_KEY == "tpl"
    assert resolve_plan_option(None).key == "tpl"
    nhv = resolve_plan_option("comprehensive_nhv")
    assert nhv.label == "Motor Comprehensive Non-High Value"
    assert "Motor Third Party Liability" in nhv.exclude_labels


# ------------------------------------------------------------ summary parsing

REFERRAL_TEXT = (
    "Your Submission Details Are As Below Referal Conditions "
    "Your policy has some referral criteria; » Error form Mulem Service data "
    "» VCC is a referral Insured Information ASSURED NAME X "
    "PREMIUM SUMMARY Quotation No Q/15/400/26/713895 Inquiry No R/10/3358413 "
    "Product Motor Comprehensive Non-High Value Status Quotation "
    "Premium AED ###.## NET TO PAY AED ###.## Submit For Review/Referral"
)


def test_referral_summary_is_classified_with_reasons_and_masked_premium() -> None:
    reading = parse_vcc_summary_text(REFERRAL_TEXT)
    assert reading.outcome == "referred"
    assert reading.referral_reasons == [
        "Error form Mulem Service data",
        "VCC is a referral",
    ]
    assert reading.quotation_reference == "Q/15/400/26/713895"
    assert reading.inquiry_reference == "R/10/3358413"
    assert reading.premium is None and reading.premium_masked is True
    assert reading.product == "Motor Comprehensive Non-High Value"


def test_quotation_summary_captures_only_a_real_premium() -> None:
    reading = parse_vcc_summary_text(
        "Your Submission Details Are As Below PREMIUM SUMMARY "
        "Quotation No Q/15/400/26/700001 Product Motor Comprehensive Non-High Value "
        "Premium AED 2,593.80 NET TO PAY AED 2,723.49"
    )
    assert reading.outcome == "quotation"
    assert reading.premium == "2,723.49"
    assert reading.premium_masked is False
    assert reading.referral_reasons == []


def test_referral_button_alone_is_not_referral_evidence() -> None:
    reading = parse_vcc_summary_text(
        "Summary Quotation No Q/15/400/26/700002 NET TO PAY AED 1,000.00 "
        "Submit For Review/Referral Edit / Modify"
    )
    assert reading.outcome == "quotation"


def test_unclassifiable_summary_is_unknown() -> None:
    assert parse_vcc_summary_text("Loading please wait").outcome == "unknown"
    assert parse_vcc_summary_text(None).outcome == "unknown"


@pytest.mark.parametrize(
    "label",
    [
        "Submit For Review/Referral",
        "Proceed To Pay",
        "Send Payment Link",
        "Issue Policy",
    ],
)
def test_forbidden_vcc_controls_are_recognised(label) -> None:
    assert is_forbidden_vcc_control(label) is True


def test_normal_controls_are_not_forbidden() -> None:
    assert is_forbidden_vcc_control("Next") is False
    assert is_forbidden_vcc_control("Edit / Modify") is False
    assert is_forbidden_vcc_control(None) is False


def test_vcc_portal_selectors_are_marked_unverified_and_live_is_blocked() -> None:
    assert VCC_PORTAL_SELECTORS_VERIFIED is False
    assert vcc_live_blockers(False)
    assert vcc_live_blockers(True) == []


# ------------------------------------------------------------------ API + flow


def _png() -> bytes:
    image = Image.new("RGB", (32, 32), color=(200, 200, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _upload(client, headers, job_id, filename, category, color=0):
    image = Image.new("RGB", (32, 32), color=(200, 200, 200 - color))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return client.post(
        f"/api/jobs/{job_id}/documents",
        headers=headers,
        files=[
            ("files", (filename, buffer.getvalue(), "image/png")),
            ("categories", (None, category)),
        ],
    )


def test_job_defaults_to_renewal_and_stores_selected_type(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    default = client.post("/api/jobs", headers=auth_headers).json()
    assert default["insurance_type"] == "renewal"
    assert set(default["required_documents"]) == {"emirates_id", "driving_licence", "mulkiya"}
    vcc = client.post(
        "/api/jobs", json={"insurance_type": "buy_vcc"}, headers=auth_headers
    ).json()
    assert vcc["insurance_type"] == "buy_vcc"
    assert set(vcc["required_documents"]) == {"emirates_id", "driving_licence", "vcc"}
    assert set(vcc["missing_documents"]) == {"emirates_id", "driving_licence", "vcc"}
    bad = client.post("/api/jobs", json={"insurance_type": "heyaza"}, headers=auth_headers)
    assert bad.status_code == 422


def test_vcc_category_rejected_on_renewal_job_but_allowed_on_vcc_job(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    renewal = client.post("/api/jobs", headers=auth_headers).json()["id"]
    assert _upload(client, auth_headers, renewal, "v.png", "vcc").status_code == 400
    vcc_job = client.post(
        "/api/jobs", json={"insurance_type": "buy_vcc"}, headers=auth_headers
    ).json()["id"]
    assert _upload(client, auth_headers, vcc_job, "v.png", "vcc").status_code == 201
    job = client.get(f"/api/jobs/{vcc_job}", headers=auth_headers).json()
    assert set(job["missing_documents"]) == {"emirates_id", "driving_licence"}


@pytest.fixture()
def vcc_extractor(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    get_settings.cache_clear()
    calls: list[str] = []

    def fake(document, images, settings):
        calls.append(document.category.value)
        if document.category == DC.emirates_id:
            return DocumentVisionExtraction(
                name_en=_ot("Test Insured"),
                emirates_id_number=_ot("784-1999-1234567-1"),
                date_of_birth=_ot("11/05/1990"),
                nationality=_ot("France"),
                gender=_ot("F"),
            )
        if document.category == DC.driving_licence:
            return DocumentVisionExtraction(
                licence_number=_ot("DL1"),
                licence_traffic_code=_ot("10704536"),
                name_en=_ot("Test Insured"),
            )
        if document.category == DC.vcc:
            return _vcc_extraction()
        return DocumentVisionExtraction()

    monkeypatch.setattr("app.services.extract.default_openai_extractor", fake)
    yield calls
    get_settings.cache_clear()


def _confirmed_vcc_job(client, headers) -> str:
    job_id = client.post(
        "/api/jobs", json={"insurance_type": "buy_vcc"}, headers=headers
    ).json()["id"]
    for i, (name, cat) in enumerate(
        [("e.png", "emirates_id"), ("d.png", "driving_licence"), ("v.png", "vcc")]
    ):
        assert _upload(client, headers, job_id, name, cat, color=i * 20).status_code == 201
    extracted = client.post(f"/api/jobs/{job_id}/extract", headers=headers)
    assert extracted.status_code == 200, extracted.text
    return job_id


def test_vcc_extraction_review_and_confirmation_flow(
    client: TestClient, auth_headers: dict[str, str], vcc_extractor
) -> None:
    job_id = _confirmed_vcc_job(client, auth_headers)
    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()

    ext = job["extraction"]
    assert ext["vcc"]["vcc_card_number"] == CARD
    assert ext["vcc"]["vcc_declaration_number"] == DECL_NO
    assert ext["vcc"]["vcc_declaration_date"] == "2026-02-26"
    assert ext["vcc"]["vcc_certificate_date"] == "2026-02-26"
    assert ext["vehicle"]["chassis_number"] == CHASSIS  # directly from the VCC
    assert ext["vehicle"]["manufacturing_year"] == "2026"
    assert job["missing_documents"] == []  # Mulkiya never required

    payload = job["review"]["payload"]
    assert payload["vcc"]["vcc_card_number"] == CARD
    assert payload["vehicle"]["plate_number"] is None

    # Emirates To Register is required and operator-selected.
    payload["additional"].update(
        {
            "phone": "0551234567",
            "email": "ops@example.test",
            "years_without_claim": "0",
            "vehicle_modifications": "no",
            "first_registration_date": "01/01/2026",
            "has_valid_insurance": "no",
            "previous_policy_type": "Motor Comprehensive",
        }
    )
    refused = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        json={"payload": payload, "acknowledged_fields": []},
        headers=auth_headers,
    )
    assert refused.status_code == 400
    assert "emirates_to_register" in refused.json()["detail"]["missing_fields"]

    payload["additional"]["registration_region"] = "Dubai"
    ok = client.post(
        f"/api/jobs/{job_id}/review/confirm",
        json={"payload": payload, "acknowledged_fields": []},
        headers=auth_headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["review"]["status"] == "confirmed"


def test_vcc_document_extraction_is_cached_on_second_run(
    client: TestClient, auth_headers: dict[str, str], vcc_extractor
) -> None:
    job_id = _confirmed_vcc_job(client, auth_headers)
    first_calls = len(vcc_extractor)
    again = client.post(f"/api/jobs/{job_id}/extract", headers=auth_headers).json()
    assert len(vcc_extractor) == first_calls  # no new OpenAI calls
    assert again["extraction_stats"]["cache_hits"] == 3


def test_vcc_dry_run_reports_vcc_stages_and_blocks_live(
    client: TestClient,
    auth_headers: dict[str, str],
    vcc_extractor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Independent of the developer's local .env: the flag is explicitly OFF here.
    monkeypatch.setenv("FIDELITY_VCC_LIVE_VERIFIED", "false")
    get_settings.cache_clear()
    job_id = _confirmed_vcc_job(client, auth_headers)
    job = client.get(f"/api/jobs/{job_id}", headers=auth_headers).json()
    payload = job["review"]["payload"]
    payload["additional"].update(
        {
            "phone": "0551234567",
            "email": "ops@example.test",
            "years_without_claim": "0",
            "vehicle_modifications": "no",
            "registration_region": "Dubai",
            "first_registration_date": "01/01/2026",
            "has_valid_insurance": "no",
            "previous_policy_type": "Motor Comprehensive",
        }
    )
    assert (
        client.post(
            f"/api/jobs/{job_id}/review/confirm",
            json={"payload": payload, "acknowledged_fields": []},
            headers=auth_headers,
        ).status_code
        == 200
    )
    response = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        json={"insurer": "fidelity_united"},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    result = response.json()["validation"]
    assert "vcc" in result["workflow_stages"]
    assert "renew" not in result["workflow_stages"]
    assert result["ready_for_live_automation"] is False
    assert any("switched off" in b for b in result["blockers"])
    available = {m["mapping_id"] for m in result["fields_available"]}
    assert {"fu.vcc.custom_card_number", "fu.vcc.custom_card_date"} <= available

    sukoon = client.post(
        f"/api/jobs/{job_id}/automation/dry-run",
        json={"insurer": "sukoon"},
        headers=auth_headers,
    ).json()["validation"]
    assert any("does not support" in b for b in sukoon["blockers"])


# -------------------------------------------------- Generate Quotation (service)


def _live_env(monkeypatch, tmp_path, verified: bool) -> None:
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "true")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    monkeypatch.setenv("FIDELITY_VCC_LIVE_VERIFIED", "true" if verified else "false")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()


def _vcc_job(payload: ReviewPayload) -> MagicMock:
    job = MagicMock()
    job.id = "job-vcc-1"
    job.insurance_type = InsuranceType.buy_vcc
    job.review = MagicMock()
    job.review.status = ReviewStatus.confirmed
    job.review.payload_json = payload.model_dump_json()
    job.review.conflicts_json = "[]"
    return job


@pytest.mark.asyncio
async def test_vcc_generate_quotation_is_blocked_until_selectors_verified(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _live_env(monkeypatch, tmp_path, verified=False)
    from app.services.automation import run_fidelity_generate_quotation

    result = await run_fidelity_generate_quotation(
        job=_vcc_job(_vcc_payload()),
        db=MagicMock(),
        body=FidelityGenerateQuotationRequest(
            acknowledge_live_draft=True, acknowledge_submit_quotation=True
        ),
        operator_username="admin",
    )
    assert result.success is False
    assert result.stopped_at == "blocked"
    assert result.playwright_launched is False
    assert result.insurance_type == "buy_vcc"
    assert any("switched off" in b for b in result.blockers)
    assert result.submit_clicked is False and result.payment_clicked is False
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_vcc_generate_quotation_reports_missing_fields_without_launching(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _live_env(monkeypatch, tmp_path, verified=True)
    from app.services.automation import run_fidelity_generate_quotation

    payload = _vcc_payload(registration_region=None)
    result = await run_fidelity_generate_quotation(
        job=_vcc_job(payload),
        db=MagicMock(),
        body=FidelityGenerateQuotationRequest(acknowledge_live_draft=True),
        operator_username="admin",
    )
    assert result.playwright_launched is False
    assert any("emirates_to_register" in b for b in result.blockers)
    get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("request_flag", [False, True])
async def test_vcc_run_is_one_shot_and_reports_the_referral(
    monkeypatch: pytest.MonkeyPatch, tmp_path, request_flag: bool
) -> None:
    """Like Renewal: no approval checkbox. The run always goes to Submit Quotation."""
    _live_env(monkeypatch, tmp_path, verified=True)
    from app.automation.fidelity.quotation_workflow import QuotationWorkflowResult
    from app.services import automation as svc

    seen: dict = {}

    def fake_blocking(portal, values, **kwargs):
        seen.update(kwargs)
        out = QuotationWorkflowResult(
            success=True,
            stopped_at="referred",
            plan_key=kwargs["plan_key"],
            plan_label="Motor Comprehensive Non-High Value",
            plan_selected=True,
            quotation_reference="Q/15/400/26/713895",
            outcome="referred",
            referral_reasons=["VCC is a referral"],
        )
        out.submit_clicked = True  # Submit Quotation on Plan Details
        return out

    monkeypatch.setattr(svc, "_execute_vcc_quotation_blocking", fake_blocking)
    result = await svc.run_fidelity_generate_quotation(
        job=_vcc_job(_vcc_payload()),
        db=MagicMock(),
        # The request flag no longer matters for VCC.
        body=FidelityGenerateQuotationRequest(
            acknowledge_live_draft=True, acknowledge_submit_quotation=request_flag
        ),
        operator_username="admin",
    )
    assert seen["acknowledge_submit_quotation"] is True  # always one-shot
    assert seen["plan_key"] == "comprehensive_nhv"  # automatic for VCC (not TPL)
    assert result.submit_clicked is True  # Submit Quotation, reported truthfully
    assert result.payment_clicked is False  # never pays
    assert result.outcome == "referred"
    assert result.referral_reasons == ["VCC is a referral"]
    assert result.quotation_reference == "Q/15/400/26/713895"
    assert result.pdf_available is False  # no PDF unless the portal provides one
    assert result.awaiting_submit_approval is False
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_renewal_generate_quotation_still_uses_the_renewal_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A Renewal job is never routed into the VCC branch."""
    _live_env(monkeypatch, tmp_path, verified=True)
    from app.services import automation as svc

    called = {"vcc": False}

    async def boom(**_kwargs):
        called["vcc"] = True
        raise AssertionError("VCC branch must not run for Renewal")

    monkeypatch.setattr(svc, "_run_fidelity_vcc_generate_quotation", boom)
    job = _vcc_job(_vcc_payload())
    job.insurance_type = InsuranceType.renewal
    job.review.status = ReviewStatus.draft  # Renewal path blocks on unconfirmed review
    result = await svc.run_fidelity_generate_quotation(
        job=job,
        db=MagicMock(),
        body=FidelityGenerateQuotationRequest(acknowledge_live_draft=True),
        operator_username="admin",
    )
    assert called["vcc"] is False
    assert result.insurance_type == "renewal"
    assert result.stopped_at == "blocked"
    get_settings.cache_clear()


# ------------------------------------------------- guards + migration (extra)


@pytest.mark.asyncio
async def test_renewal_only_endpoints_refuse_vcc_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _live_env(monkeypatch, tmp_path, verified=True)
    from app.automation.schemas import (
        FidelityBasicInfoTestRequest,
        FidelityPlanDetailsRequest,
    )
    from app.services.automation import (
        run_fidelity_basic_info_test,
        run_fidelity_plan_details,
    )

    job = _vcc_job(_vcc_payload())
    basic = await run_fidelity_basic_info_test(
        job=job,
        db=MagicMock(),
        body=FidelityBasicInfoTestRequest(acknowledge_live_draft=True),
        operator_username="admin",
    )
    assert basic.playwright_launched is False
    assert any("Renewal-only" in b for b in basic.blockers)

    plan = await run_fidelity_plan_details(
        job=job,
        db=MagicMock(),
        body=FidelityPlanDetailsRequest(acknowledge_live_draft=True),
        operator_username="admin",
    )
    assert plan.playwright_launched is False
    assert any("Renewal-only" in b for b in plan.blockers)
    get_settings.cache_clear()


def test_init_db_adds_insurance_type_to_existing_jobs_as_renewal(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing local database (jobs table without the column) keeps working."""
    from sqlalchemy import text

    from app.config import get_settings as _settings
    from app.db import get_engine, init_db, reset_engine

    data_dir = tmp_path / "olddata"
    data_dir.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _settings.cache_clear()
    reset_engine()
    _settings().ensure_directories()
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE jobs (id VARCHAR(36) NOT NULL PRIMARY KEY, "
                "status VARCHAR(20) NOT NULL, notes TEXT, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO jobs (id, status, created_at, updated_at) VALUES "
                "('old-job', 'created', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        )
    init_db()
    init_db()  # idempotent
    with engine.begin() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(jobs)")).fetchall()}
        assert "insurance_type" in cols
        value = conn.execute(
            text("SELECT insurance_type FROM jobs WHERE id='old-job'")
        ).scalar_one()
    assert value == "renewal"
    reset_engine()
    _settings.cache_clear()


@pytest.mark.asyncio
async def test_run_vcc_quotation_refuses_before_opening_a_browser(tmp_path) -> None:
    """Guards run before any page is created (session is never touched)."""
    from app.automation.fidelity.credentials import load_fidelity_portal_settings
    from app.automation.fidelity.vcc_workflow import VCC_DONE_MARKER, run_vcc_quotation

    session = MagicMock()
    session.new_page.side_effect = AssertionError("browser must not be used")
    portal = load_fidelity_portal_settings()

    # 1) Incomplete case
    incomplete = prepare_vcc_case_values(_vcc_payload(registration_region=None))
    out = await run_vcc_quotation(
        session=session, portal=portal, values=incomplete, job_id="j", pdf_dir=tmp_path
    )
    assert out.stopped_at == "case_incomplete"
    assert out.playwright_launched is False

    # 2) Invalid plan key
    ok_values = prepare_vcc_case_values(_vcc_payload())
    out = await run_vcc_quotation(
        session=session,
        portal=portal,
        values=ok_values,
        job_id="j",
        pdf_dir=tmp_path,
        plan_key="not-a-plan",
    )
    assert out.stopped_at == "invalid_plan_key"

    # 3) A quotation was already created for this job → no second one
    (tmp_path / VCC_DONE_MARKER).write_text("{}", encoding="utf-8")
    out = await run_vcc_quotation(
        session=session,
        portal=portal,
        values=ok_values,
        job_id="j",
        pdf_dir=tmp_path,
        acknowledge_submit_quotation=True,
    )
    assert out.stopped_at == "duplicate_submit_blocked"
    assert out.submit_clicked is False and out.print_clicked is False


# ------------------------------------- new data-driven fields (live-test findings)


def test_renewal_required_fields_are_unchanged_by_vcc_work() -> None:
    """The Renewal case prep must not pick up any VCC-only requirement."""
    from app.automation.fidelity.case_prep import prepare_basic_info_case_values

    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Test User",
                "emirates_id_number": "784-1962-7157624-9",
                "date_of_birth": "1962-10-24",
                "nationality": "United Arab Emirates",
            },
            "vehicle": {
                "vehicle_owner": "Test Owner",
                "plate_raw": "T/62072",
                "plate_code": "T",
                "plate_number": "62072",
                "chassis_number": "CHS123456789",
                "traffic_file_number": "10287294",
                "registration_place": "Dubai",
            },
            "additional": {
                "phone": "0557615131",
                "email": "a@example.test",
                "gender": "female",
                "registration_region": "Dubai",
                "years_without_claim": "0",
                "vehicle_modifications": "no",
            },
        }
    )
    values = prepare_basic_info_case_values(payload)
    assert values.missing_required == []  # no first-registration / agency / licence asks


def test_vcc_requires_the_portal_mandatory_basic_information_values() -> None:
    payload = _vcc_payload(
        first_registration_date=None, has_valid_insurance=None, previous_policy_type=None
    )
    payload.driving_licence.licence_issue_date = None
    payload.driving_licence.licence_place_of_issue = None
    missing = set(prepare_vcc_case_values(payload).missing_required)
    assert {
        "first_registration_date",
        "licence_issue_date",
        "licence_place_of_issue",
        "valid_insurance",  # the portal blocks Next without it (observed live)
        "previous_policy_type",
    } <= missing
    # Brand New / Agency Type are set by the portal itself — never asked for.
    assert "agency_type" not in missing
    assert "brand_new" not in missing


def test_vcc_case_values_map_operator_and_licence_data_without_defaults() -> None:
    values = prepare_vcc_case_values(
        _vcc_payload(
            has_valid_insurance="no",
            previous_policy_type="motor comprehensive",
            agency_repair="no",
        )
    )
    assert values.first_registration_date == "01/01/2026"
    assert values.licence_issue_date == "29/09/2015"
    assert values.licence_place_of_issue == "Dubai"
    assert values.valid_insurance_choice == "N"
    assert values.previous_policy_type == "Motor Comprehensive"
    assert values.agency_repair_choice == "N"
    # Nothing explicit from the operator → nothing is chosen for them.
    blank = prepare_vcc_case_values(
        _vcc_payload(has_valid_insurance=None, previous_policy_type=None)
    )
    assert blank.valid_insurance_choice is None
    assert blank.previous_policy_type is None


def test_licence_place_outside_the_portal_emirates_is_missing_not_guessed() -> None:
    payload = _vcc_payload()
    payload.driving_licence.licence_place_of_issue = "Somewhere Else"
    values = prepare_vcc_case_values(payload)
    assert values.licence_place_of_issue is None
    assert "licence_place_of_issue" in values.missing_required


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Abu Dhabi Customs", "Abu Dhabi Customs"),
        ("abu dhabi customs", "Abu Dhabi Customs"),
        ("  DUBAI  ", "Dubai Customs"),
        ("Dubai Customs", "Dubai Customs"),
        ("Hatta Customs", None),  # not offered by the portal → missing, never guessed
        ("", None),
        (None, None),
    ],
)
def test_customs_center_normalizes_only_to_portal_options(raw, expected) -> None:
    from app.insurance_types import normalize_customs_center

    assert normalize_customs_center(raw) == expected


def test_unknown_customs_center_blocks_instead_of_being_sent() -> None:
    payload = _vcc_payload()
    payload.vcc.vcc_customs_center = "Hatta Customs"
    assert "customs_center" in prepare_vcc_case_values(payload).missing_required


def test_previous_policy_type_options_match_the_portal() -> None:
    from app.automation.fidelity.case_prep import normalize_previous_policy_type

    assert normalize_previous_policy_type("motor comprehensive") == "Motor Comprehensive"
    assert (
        normalize_previous_policy_type("Third Party Liability")
        == "Motor Third Party Liability"
    )
    assert normalize_previous_policy_type("gold plan") is None


def test_verified_portal_ids_are_the_individual_vcc_variant() -> None:
    from app.automation.fidelity import vcc_selectors as v

    for css in (
        v.CUSTOM_CARD_NUMBER,
        v.CUSTOM_CARD_DATE,
        v.CUSTOM_CARD_CENTER,
        v.DATE_OF_BIRTH,
        v.EMIRATES_TO_REGISTER,
        v.EMIRATES_ID,
        v.DUBAI_TCF,
    ):
        assert css.startswith("#UnregIndVcc_")  # never the Corporate/Heyaza variants
    assert "Corp" in v.CORPORATE_VCC_FORM_PROBE
    assert len(v.CUSTOMS_CENTER_OPTIONS) == 9



# ---------------------------------- verified from the operator walkthrough (live)


NL = chr(10)  # real line breaks, as the portal's innerText has them
LIVE_SUMMARY_TEXT = NL.join(
    [
        "Your Submission Details Are As Below",
        "Referal Conditions",
        "Your policy has some referral criteria;",
        "Error form Mulem Service data",
        "VCC is a referral",
        "No existing valid insurance policy",
        "Insured Information",
        "ASSURED NAME",
        "X",
        "Premium AED ###.##",
        "NET TO PAY AED ###.##",
        "Submit For Review/Referral",
        "Edit / Modify",
    ]
)


def test_live_summary_layout_returns_every_referral_reason_separately() -> None:
    reading = parse_vcc_summary_text(LIVE_SUMMARY_TEXT)
    assert reading.outcome == "referred"
    assert reading.referral_reasons == [
        "Error form Mulem Service data",
        "VCC is a referral",
        "No existing valid insurance policy",
    ]
    assert reading.premium is None and reading.premium_masked is True


@pytest.mark.parametrize(
    "control_id", ["ReferrlBtn", "btnRefOptSubmit", "BtnPayOnline", "ManualReferrlBtn"]
)
def test_referral_and_payment_controls_are_forbidden_by_id(control_id) -> None:
    assert is_forbidden_vcc_control("", control_id) is True


def test_harmless_summary_controls_are_not_forbidden() -> None:
    for cid, label in [
        ("btnReferCancel", "Cancel"),
        ("btnSummEdit", "Edit / Modify"),
        ("btnSummGotoList", "Go To Listing"),
    ]:
        assert is_forbidden_vcc_control(label, cid) is False


def test_vcc_workflow_submits_via_plan_details_not_additional_details() -> None:
    """The verified path is Submit Quotation (#submitquotbtn) on Plan Details."""
    import inspect

    from app.automation.fidelity import vcc_workflow as w
    from app.automation.fidelity import selectors as sel
    from app.automation.fidelity.vcc_selectors import FIDELITY_VCC_WORKFLOW_STAGES

    src = inspect.getsource(w.run_vcc_quotation)
    assert "_find_submit_quotation" in src
    assert "_click_next_to_additional" not in src
    assert sel.SUBMIT_QUOTATION_ID == "#submitquotbtn"
    assert "submit_quotation" in FIDELITY_VCC_WORKFLOW_STAGES
    assert "additional_details" not in FIDELITY_VCC_WORKFLOW_STAGES
    # The referral buttons must never be referenced as click targets.
    assert "#ReferrlBtn" not in src and "#btnRefOptSubmit" not in src
    assert "locator(\"#ReferrlBtn" not in src


# ------------------------------------------------ saved-session reuse (speed-up)


def _fake_session(tmp_path, *, loaded: bool):
    from types import SimpleNamespace

    cfg = SimpleNamespace(
        storage_state_save_path=str(tmp_path / "state.json"),
        storage_state_path=str(tmp_path / "state.json"),
    )
    return SimpleNamespace(config=cfg, storage_state_loaded=loaded)


def test_logged_in_page_address_is_saved_and_reused_only_with_a_loaded_state(tmp_path) -> None:
    from app.automation.fidelity.basic_info_test import _load_home_url, _save_home_url

    url = "https://insure.fidelityunited.ae/IIRIS/abc/def/ghi"
    session = _fake_session(tmp_path, loaded=True)
    assert _load_home_url(session) is None  # nothing saved yet
    _save_home_url(session, url)
    assert _load_home_url(session) == url
    # Without a loaded storage state (no cookies) the address is never reused.
    assert _load_home_url(_fake_session(tmp_path, loaded=False)) is None


def test_non_https_or_corrupt_saved_address_is_ignored(tmp_path) -> None:
    from app.automation.fidelity.basic_info_test import _load_home_url, _save_home_url

    session = _fake_session(tmp_path, loaded=True)
    _save_home_url(session, "javascript:alert(1)")  # refused on save
    assert _load_home_url(session) is None
    (tmp_path / "state.home.json").write_text("{not json", encoding="utf-8")
    assert _load_home_url(session) is None
    (tmp_path / "state.home.json").write_text('{"url": "http://insecure"}', encoding="utf-8")
    assert _load_home_url(session) is None


@pytest.mark.asyncio
async def test_login_state_returns_as_soon_as_the_login_form_shows() -> None:
    """An expired session is detected quickly instead of after a fixed 6s wait."""
    from app.automation.fidelity.basic_info_test import _login_state

    class _Loc:
        def __init__(self, n, vis=True):
            self._n, self._vis = n, vis

        async def count(self):
            return self._n

        @property
        def first(self):
            return self

        async def is_visible(self):
            return self._vis

    class _Page:
        def __init__(self, *, motor, login):
            self.motor, self.login = motor, login
            self.waits = 0

        def locator(self, css, **_):
            return _Loc(1 if (self.motor if "has-arrow" in css else self.login) else 0)

        def get_by_role(self, *_a, **_k):
            return _Loc(0)

        async def wait_for_timeout(self, _ms):
            self.waits += 1

    assert await _login_state(_Page(motor=True, login=False)) == "app"
    login_page = _Page(motor=False, login=True)
    assert await _login_state(login_page) == "login"
    assert login_page.waits == 0  # immediate, no fixed sleep
    nothing = _Page(motor=False, login=False)
    assert await _login_state(nothing, timeout_ms=600) is None


def test_renewal_case_values_carry_an_explicit_vehicle_modified_choice_only() -> None:
    from app.automation.fidelity.case_prep import prepare_basic_info_case_values

    def build(vm):
        return prepare_basic_info_case_values(
            ReviewPayload.model_validate(
                {
                    "customer": {
                        "name_en": "T U",
                        "emirates_id_number": "784-1962-7157624-9",
                        "date_of_birth": "1962-10-24",
                        "nationality": "India",
                    },
                    "vehicle": {
                        "plate_raw": "T/62072",
                        "plate_code": "T",
                        "plate_number": "62072",
                        "chassis_number": "CHS1",
                        "traffic_file_number": "1",
                        "registration_place": "Dubai",
                    },
                    "additional": {
                        "phone": "0551111111",
                        "email": "a@b.test",
                        "gender": "female",
                        "registration_region": "Dubai",
                        "years_without_claim": "0",
                        "vehicle_modifications": vm,
                    },
                }
            )
        )

    assert build("yes").vehicle_modified_choice == "Y"
    assert build("no").vehicle_modified_choice == "N"
    assert build(None).vehicle_modified_choice is None
    assert build("maybe").vehicle_modified_choice is None


def test_customs_prompt_asks_for_the_emirate_header_line_not_logo_text() -> None:
    from app.services.extract import _category_extraction_instructions

    prompt = _category_extraction_instructions(DC.vcc)
    assert "emirate customs line" in prompt
    assert "never use it" in prompt


def test_umm_al_quwain_header_line_maps_to_portal_option() -> None:
    from app.insurance_types import normalize_customs_center

    assert normalize_customs_center("جمارك أم القيوين") == "Umm Al Quwain Customs"


# ---------------------------------------------- customs centre + digit-only fields


def test_customs_header_line_wins_over_email() -> None:
    from app.insurance_types import resolve_customs_center

    assert resolve_customs_center("جمارك دبي", "customs@uaqport.ae") == "Dubai Customs"


def test_customs_email_domain_used_when_header_is_logo_text() -> None:
    from app.insurance_types import resolve_customs_center

    assert resolve_customs_center("UAE Customs", "customs@uaqport.ae") == "Umm Al Quwain Customs"
    assert resolve_customs_center(None, "Customs@UAQPORT.ae") == "Umm Al Quwain Customs"


def test_unknown_email_domain_and_logo_text_fall_back_to_manual() -> None:
    from app.insurance_types import resolve_customs_center

    assert resolve_customs_center("UAE Customs", "info@unknown-office.ae") is None
    assert resolve_customs_center("UAE Customs", None) is None


def test_customs_resolution_reaches_the_vcc_extraction() -> None:
    raw = _vcc_extraction(vcc_customs_center=_ot("UAE Customs"))
    raw.vcc_issuer_email = _ot("customs@uaqport.ae")
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_customs_center.value == "Umm Al Quwain Customs"


def test_customs_stays_as_printed_when_nothing_resolves() -> None:
    raw = _vcc_extraction(vcc_customs_center=_ot("UAE Customs"))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_customs_center.value == "UAE Customs"


def test_digit_only_field_corrects_lookalike_letter() -> None:
    from app.services.extract import correct_digit_only

    assert correct_digit_only("20261105Z749") == ("202611052749", True)
    assert correct_digit_only("2O26 1105 2749") == ("202611052749", True)


def test_digit_only_field_with_real_letters_is_kept_and_flagged() -> None:
    from app.services.extract import correct_digit_only

    assert correct_digit_only("12ABX") == ("12ABX", False)


def test_declaration_number_correction_reaches_finalized_vcc() -> None:
    raw = _vcc_extraction(vcc_declaration_number=_ot("20261105Z749"))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_declaration_number.value == "202611052749"
    assert out.vcc_declaration_number.uncertain is False


def test_non_digit_fields_are_not_touched_by_digit_correction() -> None:
    raw = _vcc_extraction(vcc_vehicle_type=_ot("FERRARI - 488"))
    out = finalize_document_extraction(DC.vcc, raw)
    assert out.vcc_vehicle_type.value == "FERRARI - 488"


# ------------------------------------------- VCC plan fallback (Comprehensive → TPL)


def _pd_result():
    from app.automation.fidelity.plan_details_automation import PlanDetailsAutomationResult

    return PlanDetailsAutomationResult(success=False, stopped_at="start")


def _fake_select(monkeypatch, outcomes):
    import app.automation.fidelity.vcc_workflow as vw

    calls = []

    async def fake(page, plan, result):
        calls.append(plan.key)
        ok = outcomes[plan.key]
        if not ok and plan.key == "comprehensive_nhv":
            result.errors.append(f"Could not click Select Plan for {plan.label}. Refusing.")
        if not ok and plan.key == "tpl":
            result.errors.append("Could not click Select Plan for Motor Third Party Liability.")
        return ok

    monkeypatch.setattr(vw, "_select_plan_in_pane", fake)
    return calls


def test_vcc_falls_back_to_tpl_when_comprehensive_not_offered(monkeypatch) -> None:
    import asyncio

    import app.automation.fidelity.vcc_workflow as vw

    calls = _fake_select(monkeypatch, {"comprehensive_nhv": False, "tpl": True})
    plan = vw.resolve_plan_option("comprehensive_nhv")
    pd = _pd_result()
    used, ok = asyncio.run(vw._select_vcc_plan_with_fallback(None, plan, pd))
    assert ok is True
    assert used.key == "tpl"
    assert calls == ["comprehensive_nhv", "tpl"]
    assert not [e for e in pd.errors if "Could not click" in e]
    assert any("not offered for this vehicle" in w for w in pd.warnings)


def test_vcc_keeps_comprehensive_when_available(monkeypatch) -> None:
    import asyncio

    import app.automation.fidelity.vcc_workflow as vw

    calls = _fake_select(monkeypatch, {"comprehensive_nhv": True, "tpl": True})
    plan = vw.resolve_plan_option("comprehensive_nhv")
    used, ok = asyncio.run(vw._select_vcc_plan_with_fallback(None, plan, _pd_result()))
    assert ok is True and used.key == "comprehensive_nhv"
    assert calls == ["comprehensive_nhv"]


def test_other_plan_failures_do_not_fall_back(monkeypatch) -> None:
    import asyncio

    import app.automation.fidelity.vcc_workflow as vw

    async def fake(page, plan, result):
        result.errors.append("After Select Plan, the active card is not Motor Comprehensive.")
        return False

    monkeypatch.setattr(vw, "_select_plan_in_pane", fake)
    plan = vw.resolve_plan_option("comprehensive_nhv")
    used, ok = asyncio.run(vw._select_vcc_plan_with_fallback(None, plan, _pd_result()))
    assert ok is False and used.key == "comprehensive_nhv"


def test_tpl_failure_never_falls_back(monkeypatch) -> None:
    import asyncio

    import app.automation.fidelity.vcc_workflow as vw

    calls = _fake_select(monkeypatch, {"tpl": False})
    plan = vw.resolve_plan_option("tpl")
    used, ok = asyncio.run(vw._select_vcc_plan_with_fallback(None, plan, _pd_result()))
    assert ok is False and calls == ["tpl"]


def test_customs_field_definition_points_to_centre_header_not_logo() -> None:
    from app.extraction_schema import DocumentVisionExtraction
    from app.services.extract import _category_extraction_instructions

    desc = DocumentVisionExtraction.model_fields["vcc_customs_center"].description
    assert "English value as printed" not in desc
    assert "CENTRE of the header" in desc and "top-left logo" in desc
    prompt = _category_extraction_instructions(DC.vcc)
    assert "top-LEFT logo" in prompt
    assert "bottom-right" in prompt and "vcc_issuer_email" in prompt
