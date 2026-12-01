"""Name provenance regression tests: front-only, back-only and mixed upload order.

Rules under test:
- A verified front-side printed name always wins.
- Upload order never decides the name.
- Back-only: the MRZ name is prefilled, flagged needs_verification, never expanded.
- The operator must confirm or correct a flagged name before confirmation.
- A manual correction is never silently overwritten by a new extraction.
"""

from app.extraction_schema import DocumentVisionExtraction, OptionalText
from app.models import Document, DocumentCategory
from app.review_schema import (
    build_review_conflicts,
    payload_from_extraction,
    unresolved_conflict_fields,
)
from app.services.emirates_id import IdentityReadOut, apply_identity_reads, parse_td1_name
from app.services.extract import merge_document_extractions

EID = "784-1989-5393092-6"
FULL_EN = "Ravishankar Gupta Durgaprasad Katwaru Gupta"
FULL_AR = "رافيشانكار جوبتا دورجابراساد كاتوارو جوبتا"
MRZ1 = "ILARE1468503616784198953930926"
MRZ2 = "8901192M2706270IND<<<<<<<<<<<5"
MRZ3 = "GUPTA<<RAVISHANKAR<GUPTA<DURGA"
MRZ_NAME = "GUPTA RAVISHANKAR GUPTA DURGA"


def _doc(doc_id: str) -> Document:
    return Document(
        id=doc_id, job_id="job-1", category=DocumentCategory.emirates_id,
        original_filename=f"{doc_id}.png", stored_filename=f"{doc_id}.png",
        relative_path=f"uploads/{doc_id}.png", content_type="image/png", size_bytes=1,
    )


def _front_extraction() -> DocumentVisionExtraction:
    reads = [
        IdentityReadOut(side="front", name_en=FULL_EN, name_ar=FULL_AR, emirates_id_number=EID),
        IdentityReadOut(side="front", name_en=FULL_EN, name_ar=FULL_AR, emirates_id_number=EID),
    ]
    return apply_identity_reads(DocumentVisionExtraction(), reads)


def _back_extraction() -> DocumentVisionExtraction:
    return apply_identity_reads(
        DocumentVisionExtraction(),
        [IdentityReadOut(side="back", mrz_line1=MRZ1, mrz_line2=MRZ2, mrz_line3=MRZ3)],
    )


def _merge(*docs_and_extractions):
    return merge_document_extractions(
        per_document=[(_doc(d), e) for d, e in docs_and_extractions],
        model_name="m",
    )


def _field(result, name):
    return next(f for f in result.fields if f.field == name)


def test_mrz_name_line_parses_without_inventing_components():
    assert parse_td1_name(MRZ3) == MRZ_NAME
    assert "DURGAPRASAD" not in parse_td1_name(MRZ3)


# ---------------------------------------------------------------- front only


def test_front_only_uses_printed_name_and_no_verification():
    result = _merge(("front", _front_extraction()))
    assert result.customer.name_en == FULL_EN
    assert result.customer.name_ar == FULL_AR
    assert _field(result, "name_en").reason == "ok"
    assert not [i for i in result.issues if i.reason == "needs_verification"]


# ---------------------------------------------------------------- back only


def test_back_only_prefills_mrz_name_flagged_for_verification():
    result = _merge(("back", _back_extraction()))
    assert result.customer.name_en == MRZ_NAME
    field = _field(result, "name_en")
    assert field.reason == "needs_verification"
    assert field.issue == "uncertain"
    assert any(
        i.field == "name_en" and i.kind == "conflict" and i.reason == "needs_verification"
        for i in result.issues
    )


def test_back_only_never_expands_truncated_durga():
    result = _merge(("back", _back_extraction()))
    assert "DURGA" in (result.customer.name_en or "")
    assert "DURGAPRASAD" not in (result.customer.name_en or "")
    assert result.customer.name_en != FULL_EN


def test_back_only_arabic_is_unverified_not_invented():
    result = _merge(("back", _back_extraction()))
    assert _field(result, "name_ar").value is None


# ----------------------------------------------------- mixed upload order


def test_mixed_front_first_uses_front_name():
    result = _merge(("front", _front_extraction()), ("back", _back_extraction()))
    assert result.customer.name_en == FULL_EN
    assert _field(result, "name_en").reason == "ok"


def test_mixed_back_first_gives_same_name_as_front_first():
    forward = _merge(("front", _front_extraction()), ("back", _back_extraction()))
    reversed_ = _merge(("back", _back_extraction()), ("front", _front_extraction()))
    assert forward.customer.name_en == reversed_.customer.name_en == FULL_EN
    assert _field(reversed_, "name_en").reason == "ok"
    assert _field(forward, "name_en").reason == _field(reversed_, "name_en").reason


def test_mixed_order_never_leaks_mrz_name():
    for order in (
        [("front", _front_extraction()), ("back", _back_extraction())],
        [("back", _back_extraction()), ("front", _front_extraction())],
    ):
        assert _merge(*order).customer.name_en != MRZ_NAME


# -------------------------------------------------------- front disagreement


def test_disagreeing_front_readings_need_operator_entry():
    a = apply_identity_reads(DocumentVisionExtraction(), [
        IdentityReadOut(side="front", name_en="Ravi Gupta"),
    ])
    b = apply_identity_reads(DocumentVisionExtraction(), [
        IdentityReadOut(side="front", name_en="Ravishankar Gupta"),
    ])
    result = _merge(("a", a), ("b", b))
    field = _field(result, "name_en")
    assert field.value is None
    assert field.issue == "conflict"
    assert field.reason == "needs_verification"


# ----------------------------------------------- confirmation gate + protection


def test_flagged_mrz_name_blocks_until_operator_confirms():
    result = _merge(("back", _back_extraction()))
    payload = payload_from_extraction(result)
    conflicts = build_review_conflicts(result, payload)
    name_conflicts = [c for c in conflicts if c.field == "name_en"]
    assert name_conflicts and name_conflicts[0].kind == "source_conflict"
    assert "name_en" in unresolved_conflict_fields(conflicts, payload)

    payload.customer.name_en = "Ravishankar Gupta Durgaprasad Katwaru Gupta"
    for c in name_conflicts:
        c.acknowledged = True
    assert "name_en" not in unresolved_conflict_fields(conflicts, payload)


def test_verified_front_name_creates_no_review_blocker():
    result = _merge(("front", _front_extraction()), ("back", _back_extraction()))
    payload = payload_from_extraction(result)
    conflicts = build_review_conflicts(result, payload)
    assert "name_en" not in unresolved_conflict_fields(conflicts, payload)


def test_manual_correction_is_not_silently_overwritten_by_new_extraction():
    back = _merge(("back", _back_extraction()))
    payload = payload_from_extraction(back)
    payload.customer.name_en = "Operator Corrected Name"  # verified manual correction

    later = _merge(("front", _front_extraction()))
    conflicts = build_review_conflicts(later, payload, previous=None)
    manual = [c for c in conflicts if c.field == "name_en" and c.kind == "manual_vs_extracted"]
    assert manual, "a changed extraction must be surfaced against the manual value"
    assert "name_en" in unresolved_conflict_fields(conflicts, payload)
    assert payload.customer.name_en == "Operator Corrected Name"
