"""OpenAI vision extraction with per-document caching and incremental runs."""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Callable, TypedDict

from fastapi import HTTPException, status
from openai import APIError, OpenAI
from sqlalchemy.orm import Session

from app.config import Settings
from app.extraction_schema import (
    ALL_EXTRACTED_FIELDS,
    ALL_FIELDS_WITH_VCC,
    CATEGORY_FIELD_MAP,
    CATEGORY_LABELS,
    CUSTOMER_FIELDS,
    FIELD_SOURCE_CATEGORIES,
    FIELD_SOURCE_PRIORITY,
    LICENCE_FIELDS,
    MANUAL_INPUT_FIELDS,
    MULKIYA_CATEGORIES,
    VCC_FIELDS,
    VEHICLE_FIELDS,
    ConflictCandidate,
    CustomerFieldsOut,
    DocumentVisionExtraction,
    DrivingLicenceFieldsOut,
    ExtractionIssue,
    ExtractionOut,
    FieldProvenance,
    FieldReason,
    OptionalText,
    VccFieldsOut,
    VehicleFieldsOut,
)
from app.models import (
    Document,
    DocumentCategory,
    DocumentExtraction,
    DocumentExtractionStatus,
    InsuranceType,
    Job,
    JobExtraction,
    JobStatus,
)
from app.services.chassis import (
    is_valid_vin_format,
    normalize_chassis,
    refine_chassis_number,
)
from app.services.emirates_id import drop_truncated_names, refine_emirates_id
from app.services.media import prepare_vision_images

logger = logging.getLogger(__name__)

EXTRACTABLE_CATEGORIES = set(CATEGORY_FIELD_MAP.keys())

# Bump only when prompt or structured schema meaningfully changes.
EXTRACTION_PROMPT_VERSION = "7"
EXTRACTION_SCHEMA_VERSION = "7"
# VCC-only revision. Mixed into the cache key for category=vcc ONLY, so existing
# v7 Emirates ID / Driving Licence / Mulkiya caches stay valid. Bump when the VCC
# instructions or VCC post-processing change.
VCC_EXTRACTION_REVISION = "1"

# UAE RTA-style service / helpline numbers — never vehicle T.C. or plate values.
_SERVICE_HELPLINE = re.compile(r"^800\d{4,}$")
_AUTHORITY_CODE_AS_PLATE = re.compile(r"^rta\d+$", re.IGNORECASE)
# Conservative combined plate forms only (e.g. T/62072, A-12345). No guessing.
_COMBINED_PLATE = re.compile(
    r"^(?P<code>[A-Za-z]{1,3}|\d{1,2})\s*[/\-]\s*(?P<number>\d{3,8})$"
)

# Strong type evidence only — never name / nationality / DOB alone.
_EID_EVIDENCE_FIELDS = ("emirates_id_number",)
_LICENCE_EVIDENCE_FIELDS = ("licence_number", "licence_traffic_code")
# traffic_file_number alone can be a misfiled licence Traffic Code on DL pages.
_MULKIYA_BODY_EVIDENCE_FIELDS = (
    "chassis_number",
    "plate_raw",
    "plate_number",
    "vehicle_owner",
)
_MULKIYA_EVIDENCE_FIELDS = _MULKIYA_BODY_EVIDENCE_FIELDS + ("traffic_file_number",)
# A VCC carries a chassis number but is not a Mulkiya. Card/Declaration numbers are
# VCC-specific; the chassis alone must not make a VCC look like a Mulkiya.
_VCC_EVIDENCE_FIELDS = ("vcc_card_number", "vcc_declaration_number")

SYSTEM_PROMPT = """You extract data from UAE insurance identity documents.
Rules:
- Only extract text that is clearly visible on the provided page image(s).
- Extract VALUES only. Never copy printed form labels, headings, or field captions
  (English or Arabic) into any value field.
- Return null for any field that is missing, illegible, cropped, or uncertain.
- Set uncertain=true when a value is partially readable or ambiguous; prefer null if guessing would be required.
- Never invent values or copy values from other documents.
- Mixed documents on one image: if multiple document types are clearly visible
  (Emirates ID, Driving Licence, and/or Mulkiya — front and/or back), extract ALL
  fields for EACH clearly identified type into the matching schema fields. The
  uploaded category is a hint, not a restriction. Only treat a type as present when
  type-specific evidence is visible (Emirates ID number; licence number and/or
  Traffic Code No.; Mulkiya chassis / plate / vehicle T.C. No. / Owner). Do NOT
  invent a document type from shared person fields (name, nationality, date of birth)
  alone. If a type is ambiguous, set uncertain=true on the affected fields — never
  silently drop a partially readable value.
- Arabic text: transcribe exact printed Arabic characters. Do not transliterate,
  autocorrect, or swap lookalike letters (e.g. خ vs ح). If unsure, uncertain or null.
- Numeric identifiers (Emirates ID, licence number, plate number, T.C. No. /
  traffic_file_number, licence_traffic_code, chassis): keep as exact digit strings.
  Never add, remove, pad, or infer digits or zeros. Do not treat them as integers.
- Dates: when day, month, and year are unambiguous, return YYYY-MM-DD. Otherwise
  transcribe the printed date literally. Do not invent a date. Date normalization
  must never alter identifier digit fields.
- Licence geography vs authority (separate fields):
  - licence_place_of_issue = city/emirate (e.g. Abu Dhabi)
  - licence_issuing_authority = authority/organization name only if printed; else null
  Never put UAE/country into place or authority. Never return headings such as
  Licensing Authority, Place of Issue, سلطة الترخيص, or جهة الإصدار as values.
- Traffic identifiers are NOT interchangeable:
  - licence_traffic_code = Driving Licence "Traffic Code No." only (person/licence)
  - traffic_file_number = Mulkiya vehicle T.C. No. / Traffic File No. only
  Never copy a licence Traffic Code into traffic_file_number or vice versa.
- Mulkiya owner / plate / TC fields require an explicit matching label on that page:
  - vehicle_owner = Owner / المالك name on the registration (assured), not inferred
  - plate_raw = full plate string as printed when combined (e.g. T/62072)
  - plate_number = numeric plate part when separable / labelled
  - plate_code = short plate category/code only (null if not separately printed)
  - registration_place = place/emirate of registration when labelled
  - traffic_file_number = T.C. No. / Traffic File No. / رقم الملف المروري only
  If the label is absent, return null — do not guess from other numbers.
  Never use RTA helplines (800…), website contact numbers, Licensing Authority /
  سلطة الترخيص codes, or card serials (… EPM) as plate_number or traffic_file_number.
  Never put a T.C. / traffic-file number into plate_code, and never invent a plate
  code from another number.
- registration_date = value next to Reg. Date / Registration Date / تاريخ التسجيل.
- Gender/sex: only from an explicit Sex / Gender / الجنس label on Emirates ID
  (M/F or Arabic equivalent). Never infer from name, photo, or nationality.
- Leave fields for document types that are NOT present on the image as null.
- Mark uncertain=true only for the specific field that is hard to read on THIS
  document. Do not mark clear chassis/make/model/year uncertain without cause.
"""

_UNAMBIGUOUS_DMY = re.compile(
    r"^(?P<day>0?[1-9]|[12]\d|3[01])[/-](?P<month>0?[1-9]|1[0-2])[/-](?P<year>(?:19|20)\d{2})$"
)

_DATE_FIELDS = (
    "date_of_birth",
    "id_expiry",
    "licence_issue_date",
    "licence_expiry_date",
    "registration_date",
    "vcc_certificate_date",
    "vcc_declaration_date",
)

VisionExtractor = Callable[
    [Document, list, Settings],
    DocumentVisionExtraction,
]


class ExtractionStats(TypedDict):
    openai_calls: int
    cache_hits: int
    documents_considered: int
    force: bool


def _normalize(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split()).strip()
    return cleaned or None


def comparison_key(field_name: str, value: str) -> str:
    """
    Key used only for multi-document conflict grouping.

    Does not rewrite stored values; all fields use casefold equality.
    """
    return " ".join(value.split()).strip().casefold()


def _prefer_equivalent_display(candidate: str, current: str) -> bool:
    """Prefer the longer original spelling among equivalent aliases (e.g. full name)."""
    return len(candidate.strip()) > len(current.strip())


def normalize_unambiguous_date(value: str | None) -> str | None:
    """
    Convert only clear DD/MM/YYYY or DD-MM-YYYY (with 19xx/20xx year) to ISO.

    Leaves already-ISO, ambiguous, or non-date strings unchanged.
    """
    cleaned = _normalize(value)
    if cleaned is None:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        return cleaned
    match = _UNAMBIGUOUS_DMY.fullmatch(cleaned)
    if not match:
        return cleaned
    day = int(match.group("day"))
    month = int(match.group("month"))
    year = int(match.group("year"))
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return cleaned


def normalize_extraction_dates(
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """Apply conservative date normalization to date-like OptionalText fields."""
    data = extraction.model_copy(deep=True)
    for field_name in _DATE_FIELDS:
        raw: OptionalText = getattr(data, field_name)
        if raw is None or raw.value is None:
            continue
        normalized = normalize_unambiguous_date(raw.value)
        if normalized != raw.value:
            setattr(
                data,
                field_name,
                OptionalText(value=normalized, uncertain=raw.uncertain),
            )
    return data


def _digits_only(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", value)
    return digits or None


def _clear_optional(raw: OptionalText | None) -> OptionalText:
    if raw is None:
        return OptionalText()
    return OptionalText(value=None, uncertain=False)


def sanitize_identifier_lookalikes(
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """
    Drop contact/authority lookalikes from vehicle identifier fields.

    Deterministic only — does not invent replacement digits.
    """
    data = extraction.model_copy(deep=True)
    for field_name in ("traffic_file_number", "plate_number", "plate_raw"):
        raw: OptionalText = getattr(data, field_name)
        if raw is None or raw.value is None:
            continue
        digits = _digits_only(raw.value)
        compact = re.sub(r"\s+", "", raw.value)
        if digits and _SERVICE_HELPLINE.match(digits):
            setattr(data, field_name, _clear_optional(raw))
            continue
        if field_name in {"plate_number", "plate_raw"} and _AUTHORITY_CODE_AS_PLATE.match(
            compact
        ):
            setattr(data, field_name, _clear_optional(raw))
    return data


def _optional_has_value(raw: OptionalText | None) -> bool:
    """True when a non-empty value is present (uncertain values still count)."""
    if raw is None or raw.value is None:
        return False
    return _normalize(raw.value) is not None


def _has_vcc_evidence(extraction: DocumentVisionExtraction) -> bool:
    return any(
        _optional_has_value(getattr(extraction, name, None))
        for name in _VCC_EVIDENCE_FIELDS
    )


def detect_evidenced_document_types(
    extraction: DocumentVisionExtraction,
) -> frozenset[DocumentCategory]:
    """
    Detect document types from strong identifiers only.

    Shared person fields (name, nationality, DOB) never evidence a type alone.
    """
    found: set[DocumentCategory] = set()
    if any(
        _optional_has_value(getattr(extraction, name, None))
        for name in _EID_EVIDENCE_FIELDS
    ):
        found.add(DocumentCategory.emirates_id)
    if any(
        _optional_has_value(getattr(extraction, name, None))
        for name in _LICENCE_EVIDENCE_FIELDS
    ):
        found.add(DocumentCategory.driving_licence)
    vcc_found = _has_vcc_evidence(extraction)
    if vcc_found:
        found.add(DocumentCategory.vcc)
    mulkiya_fields = _MULKIYA_EVIDENCE_FIELDS
    if vcc_found:
        # VCC chassis alone is not Mulkiya evidence.
        mulkiya_fields = tuple(f for f in mulkiya_fields if f != "chassis_number")
    if any(
        _optional_has_value(getattr(extraction, name, None))
        for name in mulkiya_fields
    ):
        found.add(DocumentCategory.mulkiya)
    return frozenset(found)


def _fields_for_category(category: DocumentCategory) -> tuple[str, ...]:
    if category == DocumentCategory.mulkiya:
        return VEHICLE_FIELDS
    return CATEGORY_FIELD_MAP.get(category, ())


def contribution_fields_for_document(
    category: DocumentCategory,
    extraction: DocumentVisionExtraction,
    *,
    detected_types: frozenset[DocumentCategory] | None = None,
) -> frozenset[str]:
    """Fields this document may contribute, from upload hint plus evidenced types."""
    detected = (
        detected_types
        if detected_types is not None
        else detect_evidenced_document_types(extraction)
    )
    fields: set[str] = set(_fields_for_category(category))
    for evidenced in detected:
        fields.update(_fields_for_category(evidenced))
    return frozenset(fields)


def provenance_category_for_field(
    field_name: str,
    upload_category: DocumentCategory,
    detected_types: frozenset[DocumentCategory],
) -> DocumentCategory:
    """Prefer upload category when it can source the field; else detected type."""
    sources = FIELD_SOURCE_CATEGORIES.get(field_name, ())
    if not sources:
        return upload_category

    for source in sources:
        if upload_category == source:
            return upload_category
        if (
            upload_category in MULKIYA_CATEGORIES
            and source in MULKIYA_CATEGORIES
        ):
            return upload_category

    for source in sources:
        if source == DocumentCategory.mulkiya or source in MULKIYA_CATEGORIES:
            if DocumentCategory.mulkiya in detected_types:
                if upload_category in MULKIYA_CATEGORIES:
                    return upload_category
                return DocumentCategory.mulkiya
        elif source in detected_types:
            return source
    return upload_category


def _has_mulkiya_body_evidence(extraction: DocumentVisionExtraction) -> bool:
    """Mulkiya signals other than traffic_file_number (ambiguous vs licence TC)."""
    fields = _MULKIYA_BODY_EVIDENCE_FIELDS
    if _has_vcc_evidence(extraction):
        fields = tuple(f for f in fields if f != "chassis_number")
    return any(
        _optional_has_value(getattr(extraction, name, None)) for name in fields
    )


def coerce_category_identifier_fields(
    category: DocumentCategory,
    extraction: DocumentVisionExtraction,
    *,
    detected_types: frozenset[DocumentCategory] | None = None,
) -> DocumentVisionExtraction:
    """
    Keep licence Traffic Code and Mulkiya vehicle T.C. in separate fields.

    When only one of DL / Mulkiya is evidenced (or implied by upload category),
    clear cross-type contamination. Mixed DL+Mulkiya (with body evidence) leaves
    both sides intact. traffic_file_number alone on a DL page is treated as a
    misfiled licence Traffic Code, not Mulkiya.
    """
    data = extraction.model_copy(deep=True)
    detected = (
        detected_types
        if detected_types is not None
        else detect_evidenced_document_types(data)
    )
    has_dl = (
        DocumentCategory.driving_licence in detected
        or category == DocumentCategory.driving_licence
    )
    mulkiya_body = _has_mulkiya_body_evidence(data) or category in MULKIYA_CATEGORIES
    # Ambiguous traffic_file alone does not count as Mulkiya when DL is present.
    has_mulkiya = mulkiya_body or (
        DocumentCategory.mulkiya in detected and not has_dl
    )

    if has_dl and not mulkiya_body:
        licence_tc: OptionalText = data.licence_traffic_code or OptionalText()
        vehicle_tc: OptionalText = data.traffic_file_number or OptionalText()
        if licence_tc.value is None and vehicle_tc.value is not None:
            data.licence_traffic_code = OptionalText(
                value=vehicle_tc.value,
                uncertain=vehicle_tc.uncertain,
            )
        data.traffic_file_number = _clear_optional(data.traffic_file_number)
        data.plate_number = _clear_optional(data.plate_number)
        data.plate_code = _clear_optional(data.plate_code)
        data.plate_raw = _clear_optional(data.plate_raw)
        data.vehicle_owner = _clear_optional(data.vehicle_owner)
        data.registration_place = _clear_optional(data.registration_place)
    elif has_mulkiya and not has_dl:
        data.licence_traffic_code = _clear_optional(data.licence_traffic_code)
    elif not has_dl and not has_mulkiya:
        data.vehicle_owner = _clear_optional(data.vehicle_owner)
        data.plate_raw = _clear_optional(data.plate_raw)
        data.registration_place = _clear_optional(data.registration_place)
    return data


def suggest_plate_split(raw: str | None) -> tuple[str | None, str | None]:
    """
    Split only unambiguous combined plates (e.g. T/62072 → T, 62072).

    Returns (None, None) when the format is not a clear code/number pair.
    Does not invent digits or codes.
    """
    if raw is None:
        return None, None
    cleaned = " ".join(raw.split()).strip()
    if not cleaned:
        return None, None
    match = _COMBINED_PLATE.fullmatch(cleaned)
    if not match:
        return None, None
    return match.group("code"), match.group("number")


def apply_plate_raw_and_split(
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """
    Preserve combined plate text in plate_raw; fill empty code/number only when clear.
    """
    data = extraction.model_copy(deep=True)
    plate_raw = data.plate_raw.value if data.plate_raw else None
    plate_number = data.plate_number.value if data.plate_number else None
    plate_code = data.plate_code.value if data.plate_code else None

    combined_source = plate_raw
    if not combined_source and plate_number:
        code_guess, number_guess = suggest_plate_split(plate_number)
        if code_guess and number_guess:
            combined_source = " ".join(plate_number.split()).strip()
            data.plate_raw = OptionalText(
                value=combined_source,
                uncertain=bool(data.plate_number and data.plate_number.uncertain),
            )

    if combined_source:
        code, number = suggest_plate_split(combined_source)
        if code and not plate_code:
            data.plate_code = OptionalText(value=code, uncertain=False)
        if number:
            # If plate_number still holds the combined form, replace with number only
            # after plate_raw is preserved.
            if not plate_number or suggest_plate_split(plate_number)[1]:
                data.plate_number = OptionalText(value=number, uncertain=False)
    return data


def normalize_gender_value(value: str | None) -> str | None:
    """
    Map clear Sex/Gender OCR values to male/female.

    Returns None when the value is missing or not a reliable sex marker.
    Does not infer from names or other attributes.
    """
    if value is None:
        return None
    raw = " ".join(value.split()).strip()
    if not raw:
        return None
    folded = raw.casefold()
    if folded in {"m", "male"} or raw in {"ذكر", "ذَكَر"}:
        return "male"
    if folded in {"f", "female"} or raw in {"أنثى", "انثى", "أنثي"}:
        return "female"
    return None


def normalize_extraction_gender(
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """Keep only reliable male/female values; drop uncertain or ambiguous OCR."""
    data = extraction.model_copy(deep=True)
    raw = data.gender
    if raw is None or raw.value is None:
        return data
    if raw.uncertain:
        data.gender = OptionalText(value=None, uncertain=False)
        return data
    normalized = normalize_gender_value(raw.value)
    data.gender = OptionalText(value=normalized, uncertain=False)
    return data


_DECLARATION_WITH_DATE = re.compile(
    r"(?P<number>\d{5,})\s*[-\u2013\u2014]\s*"
    r"(?P<date>\d{1,2}\s*[/-]\s*\d{1,2}\s*[/-]\s*\d{4})"
)
_FOUR_DIGIT_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


# Arabic emirate names on VCC headers -> portal Custom Card Center option.
def assess_engine_number(value: str | None) -> tuple[str | None, bool]:
    """
    Returns (value, suspicious). Only an explicit "none" mark ('-') clears the
    value. Unusual readings are kept and flagged for the operator, never
    dropped, because real engine identifiers vary widely.

    Suspicious: a small decimal (looks like Engine HP, e.g. 3.9), no digit at
    all, or several letter words (looks like a person's name).
    """
    if not value or not value.strip():
        return None, False
    text = " ".join(value.split())
    if text in {"-", "--", "—"}:
        return None, False
    if re.fullmatch(r"\d{1,2}(\.\d+)?", text):
        return text, True
    if not re.search(r"\d", text):
        return text, True
    words = [w for w in text.split() if re.fullmatch(r"[A-Za-z0-9]+", w)]
    if len(text.split()) >= 2 and sum(1 for w in words if re.search(r"[A-Za-z]{3,}", w)) >= 2:
        return text, True
    return text, False


_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}


def _header_date_iso(value: str | None) -> str | None:
    """Certificate header date as YYYY-MM-DD: handles 18-NOV-2026 and 21/02/2025 forms."""
    if not value:
        return None
    text = " ".join(value.split())
    m = re.fullmatch(r"(\d{1,2})[-/ ]([A-Za-z]{3})[-/ ](\d{4})", text)
    if m and m.group(2).upper() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(2).upper()], int(m.group(1))).isoformat()
        except ValueError:
            return None
    return normalize_unambiguous_date(text)


def normalize_vcc_extraction(
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """
    Deterministic VCC clean-up (no invented values).

    * 'NUMBER - DD/MM/YYYY' on the Declaration No. line is split: the number stays
      in vcc_declaration_number and the date becomes vcc_declaration_date.
    * The certificate HEADER date is never used as the Declaration Date. If the
      model copied it there and no declaration-line date was printed, the value is
      flagged uncertain for operator verification.
    * Card Number and Declaration Number are kept distinct; if the model returned
      the same digits for both, both are flagged uncertain.
    * 'Model Year' like '2026 - TWO ZERO TWO SIX' becomes '2026'.
    """
    data = extraction.model_copy(deep=True)

    decl: OptionalText = data.vcc_declaration_number or OptionalText()
    decl_date: OptionalText = data.vcc_declaration_date or OptionalText()
    cert_date: OptionalText = data.vcc_certificate_date or OptionalText()
    parsed_line_date: str | None = None

    if decl.value:
        match = _DECLARATION_WITH_DATE.fullmatch(" ".join(decl.value.split()))
        if match:
            data.vcc_declaration_number = OptionalText(
                value=match.group("number"), uncertain=decl.uncertain
            )
            parsed_line_date = normalize_unambiguous_date(
                re.sub(r"\s+", "", match.group("date"))
            )
            decl = data.vcc_declaration_number

    if parsed_line_date:
        current = decl_date.value
        if not current or (cert_date.value and current == cert_date.value):
            data.vcc_declaration_date = OptionalText(
                value=parsed_line_date, uncertain=decl.uncertain
            )
        elif current != parsed_line_date:
            data.vcc_declaration_date = OptionalText(value=current, uncertain=False)
    elif (
        decl_date.value
        and cert_date.value
        and decl_date.value == cert_date.value
    ):
        # Same as the header date: kept. The model is told to read the date from the
        # Declaration No. row; when the card prints the same date there, it is correct.
        data.vcc_declaration_date = OptionalText(value=decl_date.value, uncertain=False)

    engine: OptionalText = data.vcc_engine_number or OptionalText()
    if engine.value:
        engine_value, suspicious = assess_engine_number(engine.value)
        data.vcc_engine_number = OptionalText(
            value=engine_value, uncertain=bool(suspicious or engine.uncertain)
        )

    # Client rule: the declaration date is always the certificate header Date.
    header_iso = _header_date_iso(cert_date.value)
    if header_iso:
        data.vcc_declaration_date = OptionalText(value=header_iso, uncertain=False)

    card: OptionalText = data.vcc_card_number or OptionalText()
    decl_now: OptionalText = data.vcc_declaration_number or OptionalText()
    if (
        card.value
        and decl_now.value
        and _digits_only(card.value) == _digits_only(decl_now.value)
    ):
        data.vcc_card_number = OptionalText(value=card.value, uncertain=False)
        data.vcc_declaration_number = OptionalText(value=decl_now.value, uncertain=False)

    year: OptionalText = data.manufacturing_year or OptionalText()
    if year.value and not re.fullmatch(r"(?:19|20)\d{2}", year.value.strip()):
        found = _FOUR_DIGIT_YEAR.search(year.value)
        if found:
            data.manufacturing_year = OptionalText(
                value=found.group(1), uncertain=year.uncertain
            )
    return data


# Look-alike letters OCR confuses with digits. Used only for number-only fields.
_DIGIT_LOOKALIKES = str.maketrans({
    "O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2",
    "S": "5", "G": "6", "B": "8",
})
_DIGIT_ONLY_FIELDS = (
    "vcc_card_number",
    "vcc_declaration_number",
    "licence_number",
    "licence_traffic_code",
)


def correct_digit_only(value: str | None) -> tuple[str | None, bool]:
    """
    Returns (value, ok). A digit-only field with exactly one look-alike letter
    (e.g. Z for 2) gets it swapped, when the value then becomes all digits.
    Anything else is returned unchanged with ok=False (kept, flagged).
    """
    if not value:
        return value, True
    compact = re.sub(r"[\s-]", "", value)
    if compact.isdigit():
        return compact, True
    upper = compact.upper()
    letters = sum(1 for ch in upper if ch.isalpha())
    # One look-alike letter is an OCR slip. Several letters means the value is not
    # a plain digit field, so it is kept as read and flagged.
    if letters == 1:
        fixed = upper.translate(_DIGIT_LOOKALIKES)
        if fixed.isdigit():
            return fixed, True
    return value, False


def _apply_digit_only_fields(extraction: DocumentVisionExtraction) -> DocumentVisionExtraction:
    data = extraction.model_copy(deep=True)
    for name in _DIGIT_ONLY_FIELDS:
        raw: OptionalText = getattr(data, name, None) or OptionalText()
        if not raw.value:
            continue
        value, ok = correct_digit_only(raw.value)
        setattr(data, name, OptionalText(value=value, uncertain=bool(raw.uncertain or not ok)))
    return data


def _apply_customs_center(extraction: DocumentVisionExtraction) -> DocumentVisionExtraction:
    from app.insurance_types import resolve_customs_center  # noqa: PLC0415

    data = extraction.model_copy(deep=True)
    printed = data.vcc_customs_center.value if data.vcc_customs_center else None
    email = data.vcc_issuer_email.value if data.vcc_issuer_email else None
    option = resolve_customs_center(printed, email)
    if option:
        data.vcc_customs_center = OptionalText(value=option, uncertain=False)
    return data


def finalize_document_extraction(
    category: DocumentCategory,
    extraction: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """Normalize dates/gender/plates, coerce category fields, drop lookalikes."""
    normalized = normalize_extraction_dates(extraction)
    gendered = normalize_extraction_gender(normalized)
    detected = detect_evidenced_document_types(gendered)
    coerced = coerce_category_identifier_fields(
        category, gendered, detected_types=detected
    )
    coerced = _apply_digit_only_fields(coerced)
    if category == DocumentCategory.vcc or DocumentCategory.vcc in detected:
        coerced = normalize_vcc_extraction(coerced)
        coerced = _apply_customs_center(coerced)
    # Re-detect after coerce in case identifiers moved (e.g. DL traffic code).
    detected_after = detect_evidenced_document_types(coerced)
    if category in MULKIYA_CATEGORIES or DocumentCategory.mulkiya in detected_after:
        coerced = apply_plate_raw_and_split(coerced)
    return sanitize_identifier_lookalikes(coerced)


def _category_extraction_instructions(category: DocumentCategory) -> str:
    base = (
        f"Uploaded category hint: {category.value}. "
        "Extract all fields clearly visible on these page image(s). "
        "If other document types are also clearly present on the same image(s), "
        "extract them too into their correct fields. "
        "Include English and Arabic text in the appropriate fields when they are values."
    )
    if category == DocumentCategory.emirates_id:
        return (
            base
            + " Emirates ID: emirates_id_number is the number beside ID Number / "
            "رقم الهوية on the front: 15 digits starting with 784 "
            "(784-YYYY-NNNNNNN-N). Never use the 9-digit Card Number on the back. "
            "name_en and name_ar: copy the FULL name exactly as printed on the "
            "front, every part, never shortened. Never take a name from the "
            "machine-readable lines on the back. "
            "nationality: the English country name printed after Nationality: on "
            "the front (e.g. India), never the 3-letter MRZ code. "
            "If an explicit Sex / Gender / الجنس value is printed "
            "(M/F or Arabic equivalent), put it in gender. Never infer gender from "
            "name, photo, nationality, or unlabelled MRZ characters. "
            "If a Driving Licence is also visible with a licence number / Traffic Code, "
            "fill licence fields as well."
        )
    if category == DocumentCategory.driving_licence:
        return (
            base
            + " Driving licence: put city/emirate in licence_place_of_issue; "
            "authority organization in licence_issuing_authority only if printed. "
            "Never use "
            "headings Licensing Authority / Place of Issue / سلطة الترخيص as values. "
            "If an explicit Traffic Code No. label is present, put its digits in "
            "licence_traffic_code (not traffic_file_number). "
            "Leave Mulkiya/vehicle fields null unless a Mulkiya is also clearly "
            "present with chassis/plate/vehicle T.C./Owner evidence. "
            "If an Emirates ID is also visible with an Emirates ID number, fill "
            "Emirates ID fields as well. "
            "Transcribe Arabic names exactly; do not alter lookalike letters."
        )
    if category == DocumentCategory.vcc:
        return (
            base
            + " Vehicle Clearance Certificate Card (UAE customs). Extract ONLY "
            "values that are printed: "
            "vcc_card_number = value beside Card No. / \u0631\u0642\u0645 \u0627\u0644\u0628\u0637\u0627\u0642\u0629. "
            "vcc_certificate_date = the header Date at the top (reference "
            "only). "
            "vcc_declaration_number = the number beside Declaration No. "
            "(digits only, without the trailing date). "
            "vcc_declaration_date: the application uses the certificate header Date "
            "(top right) for this value, so leave it null here. "
            "vcc_customs_center = the emirate customs line in the CENTRE of the header, "
            "the small line under the federal authority title (Arabic 'جمارك <emirate>', "
            "e.g. جمارك أم القيوين, or English '<Emirate> Customs'). Copy it as printed. "
            "The top-LEFT logo text 'UAE Customs' / جمارك الإمارات is NOT this value: "
            "never use it. Null if no emirate line is printed. "
            "vcc_issuer_email = the email printed at the bottom-right of the card "
            "(beside البريد الإلكتروني), exactly as printed, e.g. customs@uaqport.ae. "
            "Always return it when printed, even if the customs line is also read. "
            "chassis_number = value beside Chassis No. (exact string). "
            "vcc_vehicle_type = the full Vehicle Type line as printed. "
            "vehicle_make = the make only when clearly separated in that line (e.g. "
            "NISSAN); vehicle_model = the model name as printed after the make "
            "(e.g. Magnite); leave null if not clearly separable. "
            "manufacturing_year = the 4-digit Model Year only (e.g. 2026). "
            "vcc_engine_number = only the value beside Engine No.; '-' means none "
            "(null). Never the Engine HP value or a name. "
            "vcc_color, vcc_engine_number, vcc_origin_country (Origin) "
            "and vcc_importer_owner when printed. "
            "Card No., Declaration No. and chassis are three different numbers - "
            "never copy one into another. Keep every identifier as an exact string. "
            "Do NOT fill Mulkiya-only fields (plate, traffic file, registration "
            "place) from a VCC. If an Emirates ID or Driving Licence is also "
            "visible, extract those fields too."
        )
    if category in MULKIYA_CATEGORIES:
        return (
            base
            + " Mulkiya: extract Owner / المالك into vehicle_owner when labelled. "
            "For plates: put the full printed plate in plate_raw when combined "
            "(e.g. T/62072); fill plate_code and plate_number only when those parts "
            "are clear. Also fill registration_place when an emirate/place of "
            "registration is labelled. Only fill traffic_file_number when an "
            "explicit T.C. No. / Traffic File No. label is on THIS page. "
            "Also extract Reg. Date (registration_date) when visible. "
            "Do not put T.C. No. into plate_code. "
            "Never use 800… helplines, www.rta.ae contact numbers, Licensing "
            "Authority codes, or card serials as plate or traffic-file values. "
            "Leave licence_traffic_code null unless a Driving Licence is also "
            "clearly present (licence number / Traffic Code No.). "
            "Front and back of Mulkiya on one image: extract all visible vehicle "
            "fields from both sides. "
            "Only mark a field uncertain if that field is unclear on this page."
        )
    return base


def _optional_text(raw: OptionalText | None) -> tuple[str | None, bool]:
    if raw is None:
        return None, False
    return _normalize(raw.value), bool(raw.uncertain)


def _category_list_label(categories: tuple[DocumentCategory, ...] | list[DocumentCategory]) -> str:
    # Collapse legacy Mulkiya front/back into a single user-facing label.
    seen: list[str] = []
    for category in categories:
        label = CATEGORY_LABELS.get(category, category.value)
        if label not in seen:
            seen.append(label)
    if not seen:
        return "the relevant document"
    if len(seen) == 1:
        return seen[0]
    if len(seen) == 2:
        return f"{seen[0]} or {seen[1]}"
    return ", ".join(seen[:-1]) + f", or {seen[-1]}"


def _missing_reason_and_detail(
    field_name: str,
    uploaded_categories: set[DocumentCategory],
) -> tuple[FieldReason, str]:
    if field_name in MANUAL_INPUT_FIELDS:
        return (
            "manual_input_required",
            "Manual input required: this information is normally provided by the user "
            "rather than extracted from uploaded documents.",
        )

    sources = FIELD_SOURCE_CATEGORIES.get(field_name, ())
    source_uploaded = any(cat in uploaded_categories for cat in sources)
    label = _category_list_label(sources) if sources else "the relevant document"

    if sources and not source_uploaded:
        return (
            "document_not_uploaded",
            f"Document not uploaded: upload {label} to extract this field.",
        )

    return (
        "not_extracted",
        f"Not extracted: {label} was available, but this value could not be identified clearly.",
    )


def build_extraction_cache_key(
    *,
    content_sha256: str,
    model_name: str,
    category: DocumentCategory,
    settings: Settings,
) -> str:
    parts = [
        content_sha256,
        model_name,
        EXTRACTION_SCHEMA_VERSION,
        EXTRACTION_PROMPT_VERSION,
        str(settings.openai_max_pdf_pages),
        category.value,
    ]
    if category == DocumentCategory.vcc:
        # Only VCC keys depend on the VCC revision; other categories are unchanged.
        parts.append(f"vcc-rev-{VCC_EXTRACTION_REVISION}")
    material = "|".join(parts)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def ensure_document_hash(
    document: Document,
    settings: Settings,
) -> str:
    if document.content_sha256:
        return document.content_sha256
    absolute = settings.data_dir / document.relative_path
    if not absolute.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored document file is missing",
        )
    digest = hashlib.sha256(absolute.read_bytes()).hexdigest()
    document.content_sha256 = digest
    return digest


_MULKIYA_LEVEL: frozenset[DocumentCategory] = frozenset(
    {DocumentCategory.mulkiya, DocumentCategory.mulkiya_front, DocumentCategory.mulkiya_back}
)


def _choose_source(
    field_name: str,
    candidates: list[tuple[str, DocumentCategory, str]],
) -> tuple[str, DocumentCategory, str]:
    """
    Pick one (doc_id, category, value) without blocking.

    Walk FIELD_SOURCE_PRIORITY from the top. Within the top level that has a
    candidate, a valid chassis (VIN format) wins; otherwise document order.
    Fields with no priority rule use document order.
    """
    if len(candidates) == 1:
        return candidates[0]
    for rank in FIELD_SOURCE_PRIORITY.get(field_name, ()):
        level = [
            c
            for c in candidates
            if c[1] == rank or (rank in _MULKIYA_LEVEL and c[1] in _MULKIYA_LEVEL)
        ]
        if level:
            if field_name == "chassis_number":
                level.sort(key=lambda c: 0 if is_valid_vin_format(normalize_chassis(c[2])) else 1)
            if field_name in ("name_en", "name_ar"):
                # A cut-off name (e.g. from the back's MRZ) never beats the full one.
                complete = set(drop_truncated_names([c[2] for c in level]))
                level = [c for c in level if c[2] in complete] or level
            return level[0]
    return candidates[0]


_NAME_FIELDS = ("name_en", "name_ar")


def _resolve_name_field(
    field_name: str,
    entries: list[tuple[str, DocumentCategory, str, bool]],
    fields: list[FieldProvenance],
    issues: list[ExtractionIssue],
) -> str | None:
    """
    Name fields never depend on upload order.

    - Clear (verified front-side) readings are used. If they agree, done.
    - Otherwise flagged readings (e.g. the back's MRZ name) are prefilled and
      marked needs_verification, so the operator confirms or corrects them.
    - Clear readings that disagree are a conflict: no value is chosen and the
      operator enters it. Nothing is expanded or inferred.
    """
    # Only the field's authoritative sources may supply it (names: Emirates ID).
    allowed = FIELD_SOURCE_PRIORITY.get(field_name, ())
    if allowed:
        entries = [e for e in entries if e[1] in allowed]
    clear = [(d, c, v) for d, c, v, unc in entries if v and not unc]
    flagged = [(d, c, v) for d, c, v, unc in entries if v and unc]
    pool = clear or flagged
    if not pool:
        reason, detail = _missing_reason_and_detail(field_name, set())
        fields.append(
            FieldProvenance(
                field=field_name, value=None, issue="missing", reason=reason, issue_detail=detail
            )
        )
        issues.append(ExtractionIssue(field=field_name, kind="missing", detail=detail, reason=reason))
        return None
    unique: dict[str, tuple[str, DocumentCategory, str]] = {}
    for doc_id, cat, val in pool:
        key = comparison_key(field_name, val)
        existing = unique.get(key)
        if existing is None or _prefer_equivalent_display(val, existing[2]):
            unique[key] = (doc_id, cat, val)
    candidates_list = list(unique.values())
    doc_id0, cat0, val0 = candidates_list[0]

    if clear and len(candidates_list) == 1:
        fields.append(
            FieldProvenance(
                field=field_name,
                value=val0,
                source_document_id=doc_id0,
                source_category=cat0,
                issue="none",
                reason="ok",
            )
        )
        return val0

    if clear:
        value: str | None = None
        detail = "Name readings disagree. Confirm or enter the printed full name."
    elif len(candidates_list) == 1:
        value = val0
        detail = "Check this name against the card."
    else:
        value = None
        detail = "Name readings disagree. Confirm or enter the printed full name."

    if field_name == "name_ar":
        # Arabic has no machine-readable copy to check against. One reading is
        # accepted without a flag; unresolved disagreement stays blank, unhighlighted.
        if len(candidates_list) == 1 and value:
            fields.append(
                FieldProvenance(
                    field=field_name,
                    value=value,
                    source_document_id=doc_id0,
                    source_category=cat0,
                    issue="none",
                    reason="ok",
                )
            )
            return value
        fields.append(
            FieldProvenance(
                field=field_name, value=None, issue="missing", reason="not_extracted"
            )
        )
        return None

    fields.append(
        FieldProvenance(
            field=field_name,
            value=value,
            source_document_id=doc_id0,
            source_category=cat0,
            issue="conflict" if value is None or len(candidates_list) > 1 else "uncertain",
            reason="needs_verification",
            issue_detail=detail,
        )
    )
    issues.append(
        ExtractionIssue(
            field=field_name,
            kind="conflict",
            detail=detail,
            reason="needs_verification",
            document_ids=[d for d, _, _ in candidates_list],
            candidates=[
                ConflictCandidate(value=v, document_id=d, category=c)
                for d, c, v in candidates_list
            ],
        )
    )
    return value


def merge_document_extractions(
    *,
    per_document: list[tuple[Document, DocumentVisionExtraction]],
    model_name: str,
    skipped_documents: list[str] | None = None,
    uploaded_categories: set[DocumentCategory] | None = None,
    insurance_type: InsuranceType | None = None,
) -> ExtractionOut:
    """Merge per-document model outputs into a job-level extraction with provenance.

    VCC fields are merged only for Buy -> VCC jobs (or when a VCC document is
    present), so Renewal extraction output/issues are unchanged.
    """
    candidates: dict[str, list[tuple[str, DocumentCategory, str, bool]]] = defaultdict(
        list
    )
    categories = set(uploaded_categories or ())
    for document, _extraction in per_document:
        categories.add(document.category)
    include_vcc = (
        insurance_type == InsuranceType.buy_vcc
        or DocumentCategory.vcc in categories
    )
    merge_fields = ALL_FIELDS_WITH_VCC if include_vcc else ALL_EXTRACTED_FIELDS

    for document, extraction in per_document:
        detected = detect_evidenced_document_types(extraction)
        categories.update(detected)
        relevant = contribution_fields_for_document(
            document.category, extraction, detected_types=detected
        )
        for field_name in relevant:
            raw: OptionalText = getattr(extraction, field_name, OptionalText())
            value, uncertain = _optional_text(raw)
            if value is None and not uncertain:
                continue
            source_category = provenance_category_for_field(
                field_name, document.category, detected
            )
            candidates[field_name].append(
                (document.id, source_category, value or "", uncertain)
            )

    fields: list[FieldProvenance] = []
    issues: list[ExtractionIssue] = []
    resolved: dict[str, str | None] = {}

    for field_name in merge_fields:
        entries = candidates.get(field_name, [])
        if not entries:
            reason, detail = _missing_reason_and_detail(field_name, categories)
            fields.append(
                FieldProvenance(
                    field=field_name,
                    value=None,
                    issue="missing",
                    reason=reason,
                    issue_detail=detail,
                )
            )
            issues.append(
                ExtractionIssue(
                    field=field_name,
                    kind="missing",
                    detail=detail,
                    reason=reason,
                )
            )
            resolved[field_name] = None
            continue

        # Valued entries only — missing on one doc + present on another is not a conflict.
        distinct: dict[str, tuple[str, DocumentCategory, str]] = {}
        # Clear readings first, so an equal value marked uncertain elsewhere never wins.
        for doc_id, category, value, _uncertain in sorted(entries, key=lambda e: e[3]):
            if not value:
                continue
            key = comparison_key(field_name, value)
            existing = distinct.get(key)
            if existing is None:
                distinct[key] = (doc_id, category, value)
            elif _prefer_equivalent_display(value, existing[2]):
                # Same equivalence class: keep the longest/clearest spelling.
                distinct[key] = (doc_id, category, value)

        if not distinct:
            reason, detail = _missing_reason_and_detail(field_name, categories)
            fields.append(
                FieldProvenance(
                    field=field_name,
                    value=None,
                    issue="missing",
                    reason=reason,
                    issue_detail=detail,
                )
            )
            issues.append(
                ExtractionIssue(field=field_name, kind="missing", detail=detail, reason=reason)
            )
            resolved[field_name] = None
            continue

        # Never block on disagreement or uncertainty: take the highest-priority
        # source and keep the other readings only as provenance text.
        if field_name in _NAME_FIELDS:
            resolved[field_name] = _resolve_name_field(field_name, entries, fields, issues)
            continue
        readings = list(distinct.values())
        doc_id, category, value = _choose_source(field_name, readings)
        detail = None
        if len(readings) > 1:
            others = "; ".join(
                f"{cat.value}:{val}" for _, cat, val in readings if val != value
            )
            detail = f"Resolved by source priority ({category.value}). Other readings: {others}"
        fields.append(
            FieldProvenance(
                field=field_name,
                value=value,
                source_document_id=doc_id,
                source_category=category,
                issue="none",
                reason="ok",
                issue_detail=detail,
            )
        )
        resolved[field_name] = value

    # UAE licences: the issuing authority is the same as the place of issue
    # (e.g. Dubai). The card's code (e.g. STM113-3026) is not used. Applied for
    # Renewal and VCC alike, whenever a place of issue is known.
    if resolved.get("licence_place_of_issue"):
        resolved["licence_issuing_authority"] = resolved["licence_place_of_issue"]
        for fp in fields:
            if fp.field == "licence_issuing_authority":
                fp.value = resolved["licence_issuing_authority"]
                fp.issue = "none"
                fp.reason = "ok"
                fp.issue_detail = "Same as place of issue (UAE licence rule)."
                break

    return ExtractionOut(
        customer=CustomerFieldsOut(**{k: resolved[k] for k in CUSTOMER_FIELDS}),
        driving_licence=DrivingLicenceFieldsOut(
            **{k: resolved[k] for k in LICENCE_FIELDS}
        ),
        vehicle=VehicleFieldsOut(**{k: resolved[k] for k in VEHICLE_FIELDS}),
        vcc=VccFieldsOut(**{k: resolved.get(k) for k in VCC_FIELDS}),
        fields=fields,
        issues=issues,
        model=model_name,
        extracted_at=datetime.now(timezone.utc),
        skipped_documents=skipped_documents or [],
    )


def default_openai_extractor(
    document: Document,
    images: list,
    settings: Settings,
) -> DocumentVisionExtraction:
    if not settings.openai_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OpenAI API key is not configured",
        )

    client = OpenAI(api_key=settings.openai_api_key)
    content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"{_category_extraction_instructions(document.category)} "
                f"Page images provided: {len(images)}."
            ),
        }
    ]
    for image in images:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": image.data_url, "detail": "high"},
            }
        )

    try:
        completion = client.beta.chat.completions.parse(
            model=settings.openai_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            response_format=DocumentVisionExtraction,
        )
    except APIError as exc:
        logger.exception(
            "OpenAI API error during extraction document_id=%s",
            document.id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Document extraction provider request failed",
        ) from exc
    except Exception as exc:
        logger.exception(
            "Unexpected extraction failure document_id=%s",
            document.id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Document extraction failed",
        ) from exc

    message = completion.choices[0].message
    if getattr(message, "refusal", None):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Extraction model refused to process one of the documents",
        )
    parsed = message.parsed
    if parsed is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Extraction model returned invalid structured output",
        )
    if document.category in MULKIYA_CATEGORIES or document.category == DocumentCategory.vcc:
        parsed.chassis_number = refine_chassis_number(
            client, settings.openai_model, images, parsed.chassis_number
        )
    if document.category == DocumentCategory.emirates_id:
        parsed = refine_emirates_id(client, settings.openai_model, images, parsed)
    return parsed


def _cache_is_reusable(
    *,
    cached: DocumentExtraction | None,
    content_sha256: str,
    cache_key: str,
    force: bool,
) -> bool:
    if force or cached is None:
        return False
    return (
        cached.status == DocumentExtractionStatus.success
        and cached.payload_json is not None
        and cached.content_sha256 == content_sha256
        and cached.cache_key == cache_key
        and cached.schema_version == EXTRACTION_SCHEMA_VERSION
        and cached.prompt_version == EXTRACTION_PROMPT_VERSION
    )


def _upsert_document_cache(
    db: Session,
    *,
    document: Document,
    content_sha256: str,
    cache_key: str,
    settings: Settings,
    payload: DocumentVisionExtraction | None,
    status_value: DocumentExtractionStatus,
    error_message: str | None,
) -> DocumentExtraction:
    row = (
        db.query(DocumentExtraction)
        .filter(DocumentExtraction.document_id == document.id)
        .one_or_none()
    )
    if row is None:
        row = DocumentExtraction(document_id=document.id, job_id=document.job_id)
        db.add(row)
    row.job_id = document.job_id
    row.content_sha256 = content_sha256
    row.cache_key = cache_key
    row.model_name = settings.openai_model
    row.schema_version = EXTRACTION_SCHEMA_VERSION
    row.prompt_version = EXTRACTION_PROMPT_VERSION
    row.payload_json = payload.model_dump_json() if payload is not None else None
    row.status = status_value
    row.error_message = error_message
    db.add(row)
    return row


def _purge_stale_document_caches(db: Session, job: Job, active_doc_ids: set[str]) -> None:
    """Drop cached extractions for documents no longer on the job (or no longer extractable)."""
    stale = (
        db.query(DocumentExtraction)
        .filter(
            DocumentExtraction.job_id == job.id,
            DocumentExtraction.document_id.notin_(active_doc_ids)
            if active_doc_ids
            else True,
        )
        .all()
    )
    for row in stale:
        db.delete(row)


def run_job_extraction(
    *,
    job: Job,
    db: Session,
    settings: Settings,
    extractor: VisionExtractor | None = None,
    force: bool = False,
) -> tuple[ExtractionOut, ExtractionStats]:
    """
    Incrementally extract documents: reuse valid per-document cache entries,
    call OpenAI only for new/changed/failed/invalid (or all when force=True).
    """
    if not job.documents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload at least one document before extraction",
        )

    extractable = [d for d in job.documents if d.category in EXTRACTABLE_CATEGORIES]
    skipped = [d.id for d in job.documents if d.category not in EXTRACTABLE_CATEGORIES]
    if not extractable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "No extractable documents found. Upload Emirates ID, driving licence, "
                "Mulkiya, or a Vehicle Clearance Certificate (VCC)."
            ),
        )

    if extractor is None and not settings.openai_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OpenAI API key is not configured",
        )

    vision_extractor = extractor or default_openai_extractor
    job.status = JobStatus.extracting
    db.add(job)
    db.commit()

    active_ids = {d.id for d in extractable}
    _purge_stale_document_caches(db, job, active_ids)
    db.commit()

    per_document: list[tuple[Document, DocumentVisionExtraction]] = []
    openai_calls = 0
    cache_hits = 0

    try:
        for document in extractable:
            content_sha256 = ensure_document_hash(document, settings)
            cache_key = build_extraction_cache_key(
                content_sha256=content_sha256,
                model_name=settings.openai_model,
                category=document.category,
                settings=settings,
            )
            cached = (
                db.query(DocumentExtraction)
                .filter(DocumentExtraction.document_id == document.id)
                .one_or_none()
            )

            if _cache_is_reusable(
                cached=cached,
                content_sha256=content_sha256,
                cache_key=cache_key,
                force=force,
            ):
                assert cached is not None and cached.payload_json
                parsed = DocumentVisionExtraction.model_validate_json(cached.payload_json)
                per_document.append((document, parsed))
                cache_hits += 1
                logger.info(
                    "Cache hit document_id=%s category=%s",
                    document.id,
                    document.category.value,
                )
                continue

            absolute = settings.data_dir / document.relative_path
            images = prepare_vision_images(
                absolute_path=absolute,
                content_type=document.content_type,
                settings=settings,
            )
            logger.info(
                "Extracting document_id=%s category=%s pages=%s model=%s force=%s",
                document.id,
                document.category.value,
                len(images),
                settings.openai_model,
                force,
            )
            try:
                parsed = finalize_document_extraction(
                    document.category,
                    vision_extractor(document, images, settings),
                )
                openai_calls += 1
                _upsert_document_cache(
                    db,
                    document=document,
                    content_sha256=content_sha256,
                    cache_key=cache_key,
                    settings=settings,
                    payload=parsed,
                    status_value=DocumentExtractionStatus.success,
                    error_message=None,
                )
                db.add(document)
                db.commit()
                per_document.append((document, parsed))
            except HTTPException as exc:
                _upsert_document_cache(
                    db,
                    document=document,
                    content_sha256=content_sha256,
                    cache_key=cache_key,
                    settings=settings,
                    payload=None,
                    status_value=DocumentExtractionStatus.failed,
                    error_message=str(exc.detail),
                )
                db.commit()
                raise

        result = merge_document_extractions(
            per_document=per_document,
            model_name=settings.openai_model,
            skipped_documents=skipped,
            uploaded_categories={d.category for d in job.documents},
            insurance_type=job.insurance_type,
        )
        _persist_extraction(
            db, job, result, error_message=None, needs_refresh=False
        )
        job.status = JobStatus.review
        db.add(job)
        db.commit()

        from app.services.review import reconcile_review_after_extraction

        db.refresh(job)
        reconcile_review_after_extraction(db, job, result)

        stats: ExtractionStats = {
            "openai_calls": openai_calls,
            "cache_hits": cache_hits,
            "documents_considered": len(extractable),
            "force": force,
        }
        return result, stats
    except HTTPException as exc:
        _mark_failed(db, job, settings, str(exc.detail))
        raise
    except Exception as exc:
        logger.exception("Extraction failed for job_id=%s", job.id)
        _mark_failed(db, job, settings, "Document extraction failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Document extraction failed",
        ) from exc


# Public alias used by tests
merge_document_extracted = merge_document_extractions


def _persist_extraction(
    db: Session,
    job: Job,
    result: ExtractionOut,
    error_message: str | None,
    needs_refresh: bool = False,
) -> JobExtraction:
    existing = (
        db.query(JobExtraction).filter(JobExtraction.job_id == job.id).one_or_none()
    )
    payload = result.model_dump_json()
    if existing:
        existing.payload_json = payload
        existing.model_name = result.model
        existing.error_message = error_message
        existing.needs_refresh = needs_refresh
        db.add(existing)
        return existing

    row = JobExtraction(
        job_id=job.id,
        model_name=result.model,
        payload_json=payload,
        error_message=error_message,
        needs_refresh=needs_refresh,
    )
    db.add(row)
    return row


def _mark_failed(
    db: Session,
    job: Job,
    settings: Settings,
    message: str,
) -> None:
    job.status = JobStatus.failed
    db.add(job)
    existing = (
        db.query(JobExtraction).filter(JobExtraction.job_id == job.id).one_or_none()
    )
    if existing and existing.payload_json and not existing.error_message:
        existing.error_message = message
        existing.needs_refresh = True
        db.add(existing)
        db.commit()
        return

    empty = ExtractionOut(
        customer=CustomerFieldsOut(),
        driving_licence=DrivingLicenceFieldsOut(),
        vehicle=VehicleFieldsOut(),
        fields=[],
        issues=[],
        model=settings.openai_model,
        extracted_at=datetime.now(timezone.utc),
    )
    if existing:
        existing.error_message = message
        existing.payload_json = empty.model_dump_json()
        existing.model_name = settings.openai_model
        existing.needs_refresh = False
        db.add(existing)
    else:
        db.add(
            JobExtraction(
                job_id=job.id,
                model_name=settings.openai_model,
                payload_json=empty.model_dump_json(),
                error_message=message,
                needs_refresh=False,
            )
        )
    db.commit()
