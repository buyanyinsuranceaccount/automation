from types import SimpleNamespace

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.services.emirates_id import (
    IdentityReadOut,
    apply_identity_reads,
    drop_truncated_names,
    mrz_check_digit,
    normalize_emirates_id,
    parse_td1_mrz,
    refine_emirates_id,
)

# Real card used in the bug report (back-side MRZ, front-side values).
MRZ1 = "ILARE1468503616784198953930926"
MRZ2 = "8901192M2706270IND<<<<<<<<<<<5"
MRZ3 = "GUPTA<<RAVISHANKAR<GUPTA<DURGA"
EID = "784-1989-5393092-6"
FULL_EN = "Ravishankar Gupta Durgaprasad Katwaru Gupta"
FULL_AR = "رافيشانكار جوبتا دورجابراساد كاتوارو جوبتا"
MRZ_NAME = "RAVISHANKAR GUPTA DURGA"  # what the app showed: the cut-off MRZ name


def test_truncated_mrz_name_never_wins_within_one_image():
    first = DocumentVisionExtraction(name_en=OptionalText(value=MRZ_NAME))
    reads = [IdentityReadOut(side="front", name_en=FULL_EN), IdentityReadOut(side="front", name_en=FULL_EN)]
    out = apply_identity_reads(first, reads)
    assert out.name_en.value == FULL_EN


def test_drop_truncated_names_handles_arabic_spacing():
    short = "رافيشانكار جوبتا"
    assert drop_truncated_names([short, FULL_AR]) == [FULL_AR]


def test_full_name_agreed_by_reads_wins_over_truncated_first_reading():
    first = DocumentVisionExtraction(name_en=OptionalText(value=MRZ_NAME))
    reads = [IdentityReadOut(side="front", name_en=FULL_EN), IdentityReadOut(side="front", name_en=FULL_EN)]
    out = apply_identity_reads(first, reads)
    assert out.name_en.value == FULL_EN
    assert out.name_en.uncertain is False


def test_merge_full_front_name_beats_truncated_back_name():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    def doc(i):
        return Document(id=i, job_id="j", category=DocumentCategory.emirates_id,
                        original_filename=f"{i}.png", stored_filename=f"{i}.png",
                        relative_path=f"u/{i}.png", content_type="image/png", size_bytes=1)

    back = apply_identity_reads(DocumentVisionExtraction(),
                                [IdentityReadOut(side="back", mrz_line3=MRZ3)])
    front = apply_identity_reads(DocumentVisionExtraction(),
                                 [IdentityReadOut(side="front", name_en=FULL_EN),
                                  IdentityReadOut(side="front", name_en=FULL_EN)])
    result = merge_document_extractions(
        per_document=[(doc("back"), back), (doc("front"), front)], model_name="m"
    )
    assert result.customer.name_en == FULL_EN
def test_printed_nationality_wins_over_mrz_code():
    first = DocumentVisionExtraction(nationality=OptionalText(value="IND"))
    reads = [IdentityReadOut(nationality="India"), IdentityReadOut(nationality="India")]
    out = apply_identity_reads(first, reads)
    assert out.nationality.value == "India"
    assert out.nationality.uncertain is False


def test_back_only_mrz_code_becomes_country_name():
    reads = [IdentityReadOut(mrz_line1=MRZ1, mrz_line2=MRZ2)]
    out = apply_identity_reads(DocumentVisionExtraction(), reads)
    assert out.nationality.value == "India"


def test_known_and_unknown_codes():
    from app.services.emirates_id import nationality_name

    assert nationality_name("GBR") == "United Kingdom"
    assert nationality_name("ARE") == "United Arab Emirates"
    assert nationality_name("XYZ") == "XYZ"  # unknown code kept, not guessed
    assert nationality_name("  India ") == "India"


def test_merge_front_and_back_agree_on_india():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    def doc(i):
        return Document(id=i, job_id="j", category=DocumentCategory.emirates_id,
                        original_filename=f"{i}.png", stored_filename=f"{i}.png",
                        relative_path=f"u/{i}.png", content_type="image/png", size_bytes=1)

    back = apply_identity_reads(DocumentVisionExtraction(),
                                [IdentityReadOut(mrz_line1=MRZ1, mrz_line2=MRZ2)])
    front = apply_identity_reads(
        DocumentVisionExtraction(nationality=OptionalText(value="India")),
        [IdentityReadOut(nationality="India")],
    )
    result = merge_document_extractions(
        per_document=[(doc("back"), back), (doc("front"), front)], model_name="m"
    )
    assert result.customer.nationality == "India"


WRONG_AR = FULL_AR.replace("رافيشانكار", "رافيشنكار")  # missing alef, as read in the bug report


def test_consensus_fixes_single_wrong_arabic_read():
    from app.services.emirates_id import consensus_text

    text, resolved = consensus_text([WRONG_AR, FULL_AR, FULL_AR])
    assert text == FULL_AR
    assert resolved is True


def test_consensus_unanimous_is_resolved():
    from app.services.emirates_id import consensus_text

    assert consensus_text([FULL_AR, FULL_AR]) == (FULL_AR, True)


def test_consensus_two_different_reads_cannot_be_resolved():
    from app.services.emirates_id import consensus_text

    text, resolved = consensus_text([WRONG_AR, FULL_AR])
    assert resolved is False


def test_consensus_all_different_is_not_resolved():
    from app.services.emirates_id import consensus_text

    _, resolved = consensus_text(["Ravi Gupta", "Ravishankar Gupta", "Ravi G."])
    assert resolved is False


def test_front_arabic_variation_is_corrected_without_flag():
    reads = [
        IdentityReadOut(side="front", name_en=FULL_EN, name_ar=WRONG_AR),
        IdentityReadOut(side="front", name_en=FULL_EN, name_ar=FULL_AR),
        IdentityReadOut(side="front", name_en=FULL_EN, name_ar=FULL_AR),
    ]
    out = apply_identity_reads(DocumentVisionExtraction(), reads)
    assert out.name_ar.value == FULL_AR
    assert out.name_ar.uncertain is False


def _licence_doc(doc_id):
    from app.models import Document, DocumentCategory

    return Document(id=doc_id, job_id="j", category=DocumentCategory.driving_licence,
                    original_filename="l.png", stored_filename="l.png",
                    relative_path="u/l.png", content_type="image/png", size_bytes=1)


def test_issuing_authority_equals_place_of_issue_even_when_code_extracted():
    from app.services.extract import merge_document_extractions

    lic = DocumentVisionExtraction(
        licence_place_of_issue=OptionalText(value="Dubai"),
        licence_issuing_authority=OptionalText(value="STM113-3026"),
        licence_number=OptionalText(value="4262384"),
    )
    result = merge_document_extractions(per_document=[(_licence_doc("l1"), lic)], model_name="m")
    assert result.driving_licence.licence_issuing_authority == "Dubai"
    assert result.driving_licence.licence_place_of_issue == "Dubai"


def test_issuing_authority_kept_when_no_place_of_issue():
    from app.services.extract import merge_document_extractions

    lic = DocumentVisionExtraction(licence_issuing_authority=OptionalText(value="Some Authority"))
    result = merge_document_extractions(per_document=[(_licence_doc("l2"), lic)], model_name="m")
    assert result.driving_licence.licence_issuing_authority == "Some Authority"


ESSA_AR = "عيسى زاهد يحيى"
ESSA_AR_VARIANT = "عيسي زاهد يحيي"  # same name, ى read as ي


def test_arabic_letter_form_variants_count_as_agreement():
    reads = [
        IdentityReadOut(side="front", name_en="Essa Zahid Yahya", name_ar=ESSA_AR),
        IdentityReadOut(side="front", name_en="Essa Zahid Yahya", name_ar=ESSA_AR_VARIANT),
    ]
    out = apply_identity_reads(DocumentVisionExtraction(), reads)
    assert out.name_ar.value in {ESSA_AR, ESSA_AR_VARIANT}
    assert out.name_ar.uncertain is False


def test_back_side_never_supplies_an_arabic_name():
    first = DocumentVisionExtraction(name_ar=OptionalText(value="الطالب"))  # occupation text on the back
    out = apply_identity_reads(first, [IdentityReadOut(side="back", mrz_line1=MRZ1, mrz_line2=MRZ2)])
    assert out.name_ar.value is None


def test_front_and_back_merge_gives_front_arabic_name_without_flag():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    def doc(i):
        return Document(id=i, job_id="j", category=DocumentCategory.emirates_id,
                        original_filename=f"{i}.png", stored_filename=f"{i}.png",
                        relative_path=f"u/{i}.png", content_type="image/png", size_bytes=1)

    back = apply_identity_reads(DocumentVisionExtraction(name_ar=OptionalText(value="الطالب")),
                                [IdentityReadOut(side="back", mrz_line1=MRZ1, mrz_line2=MRZ2)])
    front = apply_identity_reads(DocumentVisionExtraction(), [
        IdentityReadOut(side="front", name_ar=ESSA_AR),
        IdentityReadOut(side="front", name_ar=ESSA_AR_VARIANT),
    ])
    for order in ([("back", back), ("front", front)], [("front", front), ("back", back)]):
        result = merge_document_extractions(
            per_document=[(doc(i), e) for i, e in order], model_name="m"
        )
        assert result.customer.name_ar in {ESSA_AR, ESSA_AR_VARIANT}
        field = next(f for f in result.fields if f.field == "name_ar")
        assert field.reason == "ok"


def test_engine_number_suspicious_values_are_kept_and_flagged_not_dropped():
    from app.services.extract import assess_engine_number

    assert assess_engine_number("-") == (None, False)  # printed "none"
    assert assess_engine_number("3.9") == ("3.9", True)  # looks like Engine HP
    assert assess_engine_number("ESSA 2AHIO YAHYA") == ("ESSA 2AHIO YAHYA", True)  # name-like
    assert assess_engine_number("ND23792") == ("ND23792", False)
    assert assess_engine_number("F096264") == ("F096264", False)


def test_customs_center_exact_matching_lives_in_portal_adapter():
    from app.insurance_types import normalize_customs_center

    assert normalize_customs_center("Umm Al Quwain Customs") == "Umm Al Quwain Customs"
    assert normalize_customs_center("dubai") == "Dubai Customs"
    assert normalize_customs_center("جمارك أم القيوين") == "Umm Al Quwain Customs"
    assert normalize_customs_center("دبي") == "Dubai Customs"
    # Not a portal option: returns None so the operator enters it (manual fallback).
    assert normalize_customs_center("UAE CUSTOMS") is None
    assert normalize_customs_center("GCC STANDARD") is None


def test_location_text_is_never_mapped_to_customs_center():
    from app.insurance_types import normalize_customs_center

    assert normalize_customs_center("شارع دبي") is None  # street address
    assert normalize_customs_center("Dubai Marina, Dubai") is None
    assert normalize_customs_center("Al Futtaim Motors Company Dubai") is None


def test_unknown_customs_center_falls_back_to_manual_entry():
    from app.insurance_types import normalize_customs_center

    assert normalize_customs_center("Khor Fakkan Customs") is None
    assert normalize_customs_center("Federal Authority for Identity, Citizenship, Customs") is None


def test_extraction_preserves_the_printed_customs_authority():
    from app.models import DocumentCategory
    from app.services.extract import finalize_document_extraction

    raw = DocumentVisionExtraction(vcc_customs_center=OptionalText(value="UAE CUSTOMS"))
    out = finalize_document_extraction(DocumentCategory.vcc, raw)
    assert out.vcc_customs_center.value == "UAE CUSTOMS"


def test_customs_prompt_does_not_force_portal_options():
    from app.services.extract import _category_extraction_instructions
    from app.models import DocumentCategory

    prompt = _category_extraction_instructions(DocumentCategory.vcc)
    assert "vcc_customs_center" in prompt
    assert "EXACTLY one of" not in prompt
    assert "Umm Al Quwain Customs." not in prompt


def test_portal_lists_live_in_the_selector_module_only():
    import app.services.extract as extract_module
    from app.automation.fidelity import vcc_selectors

    assert "Umm Al Quwain Customs" in vcc_selectors.CUSTOMS_CENTER_OPTIONS
    assert set(vcc_selectors.CUSTOMS_CENTER_ARABIC_NAMES.values()) <= set(
        vcc_selectors.CUSTOMS_CENTER_OPTIONS
    )
    assert not hasattr(extract_module, "_ARABIC_CUSTOMS")


def test_unusual_but_legitimate_engine_identifiers_are_not_flagged():
    from app.services.extract import assess_engine_number

    for value in ("2GR-FKS 1234567", "M20A 123456", "K24Z7-1234567", "123456"):
        assert assess_engine_number(value) == (value, False), value


def test_engine_number_is_kept_without_a_badge_and_does_not_block_review():
    from app.models import Document, DocumentCategory
    from app.review_schema import build_review_conflicts, payload_from_extraction
    from app.services.extract import merge_document_extractions

    vcc_doc = Document(id="v1", job_id="j", category=DocumentCategory.vcc,
                       original_filename="v.png", stored_filename="v.png",
                       relative_path="u/v.png", content_type="image/png", size_bytes=1)
    raw = DocumentVisionExtraction(vcc_engine_number=OptionalText(value="3.9", uncertain=True))
    result = merge_document_extractions(per_document=[(vcc_doc, raw)], model_name="m")
    field = next(f for f in result.fields if f.field == "vcc_engine_number")
    assert field.value == "3.9"
    assert field.reason == "ok"
    assert not [c for c in build_review_conflicts(result, payload_from_extraction(result))
                if c.field == "vcc_engine_number"]


def test_missing_value_is_blank_and_unflagged():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    vcc_doc = Document(id="v2", job_id="j", category=DocumentCategory.vcc,
                       original_filename="v.png", stored_filename="v.png",
                       relative_path="u/v.png", content_type="image/png", size_bytes=1)
    result = merge_document_extractions(
        per_document=[(vcc_doc, DocumentVisionExtraction())], model_name="m"
    )
    field = next(f for f in result.fields if f.field == "vcc_engine_number")
    assert field.value is None
    assert field.reason != "needs_verification"


def test_vcc_finalize_keeps_and_flags_hp_like_engine_number():
    from app.models import DocumentCategory
    from app.services.extract import finalize_document_extraction

    raw = DocumentVisionExtraction(vcc_engine_number=OptionalText(value="3.9"))
    out = finalize_document_extraction(DocumentCategory.vcc, raw)
    assert out.vcc_engine_number.value == "3.9"
    assert out.vcc_engine_number.uncertain is True


def test_single_arabic_reading_is_accepted_without_flag():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    doc = Document(id="f", job_id="j", category=DocumentCategory.emirates_id,
                   original_filename="f.png", stored_filename="f.png",
                   relative_path="u/f.png", content_type="image/png", size_bytes=1)
    raw = DocumentVisionExtraction(name_ar=OptionalText(value=ESSA_AR, uncertain=True))
    result = merge_document_extractions(per_document=[(doc, raw)], model_name="m")
    field = next(f for f in result.fields if f.field == "name_ar")
    assert result.customer.name_ar == ESSA_AR
    assert field.reason == "ok"


def test_disagreeing_arabic_readings_stay_blank_without_flag():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    def doc(i):
        return Document(id=i, job_id="j", category=DocumentCategory.emirates_id,
                        original_filename=f"{i}.png", stored_filename=f"{i}.png",
                        relative_path=f"u/{i}.png", content_type="image/png", size_bytes=1)

    a = DocumentVisionExtraction(name_ar=OptionalText(value="الاسم الأول"))
    b = DocumentVisionExtraction(name_ar=OptionalText(value="اسم آخر تماما"))
    result = merge_document_extractions(per_document=[(doc("a"), a), (doc("b"), b)], model_name="m")
    field = next(f for f in result.fields if f.field == "name_ar")
    assert result.customer.name_ar is None
    assert field.reason != "needs_verification"


def test_arabic_name_never_gets_a_verification_badge_from_back_side():
    from app.models import Document, DocumentCategory
    from app.services.extract import merge_document_extractions

    back = apply_identity_reads(DocumentVisionExtraction(name_ar=OptionalText(value="الطالب")),
                                [IdentityReadOut(side="back", mrz_line1=MRZ1, mrz_line2=MRZ2)])
    doc = Document(id="b", job_id="j", category=DocumentCategory.emirates_id,
                   original_filename="b.png", stored_filename="b.png",
                   relative_path="u/b.png", content_type="image/png", size_bytes=1)
    result = merge_document_extractions(per_document=[(doc, back)], model_name="m")
    field = next(f for f in result.fields if f.field == "name_ar")
    assert field.reason != "needs_verification"
