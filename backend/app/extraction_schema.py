"""Pydantic schemas for OpenAI structured extraction and API responses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.models import DocumentCategory

IssueKind = Literal["missing", "uncertain", "conflict"]
FieldReason = Literal[
    "ok",
    "document_not_uploaded",
    "not_extracted",
    "manual_input_required",
    "needs_verification",
]


class OptionalText(BaseModel):
    """Single text value from the model. Use null when not clearly visible."""

    value: str | None = None
    uncertain: bool = False


class DocumentVisionExtraction(BaseModel):
    """
    Per-document structured output returned by the vision model.
    All fields are optional; the model must not invent values.
    Extract field VALUES only — never copy printed form labels or headings.
    """

    # Customer / Emirates ID
    name_en: OptionalText = Field(
        default_factory=OptionalText,
        description="Person's full name in English as printed (value only).",
    )
    name_ar: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Person's full Arabic name exactly as printed, character by character. "
            "Do not transliterate, autocorrect, or substitute lookalike Arabic letters "
            "(e.g. خ vs ح). If a letter is unclear, set uncertain=true or null — "
            "never guess."
        ),
    )
    emirates_id_number: OptionalText = Field(
        default_factory=OptionalText,
        description="Emirates ID number digits/value, not the ID Number label.",
    )
    date_of_birth: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Date of birth value. Use YYYY-MM-DD only when day, month, and year "
            "are unambiguous; otherwise transcribe literally."
        ),
    )
    nationality: OptionalText = Field(
        default_factory=OptionalText,
        description="Nationality value as printed, not the Nationality heading.",
    )
    id_expiry: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Emirates ID expiry date value. Prefer YYYY-MM-DD when unambiguous."
        ),
    )
    gender: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Emirates ID only: value beside an explicit Sex / Gender / الجنس label "
            "(e.g. M, F, Male, Female, ذكر, أنثى). Return only what is printed. "
            "Null if the label is missing or unclear. Never infer from name, photo, "
            "nationality, or MRZ unless Sex/Gender is explicitly labelled on the page."
        ),
    )

    # Driving licence
    licence_number: OptionalText = Field(
        default_factory=OptionalText,
        description="Driving licence number value, not the Licence No. label.",
    )
    licence_issue_date: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Licence issue date value. Prefer YYYY-MM-DD when day/month/year "
            "are unambiguous."
        ),
    )
    licence_expiry_date: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Licence expiry date value. Prefer YYYY-MM-DD when unambiguous."
        ),
    )
    licence_place_of_issue: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Place of issue city or emirate value (e.g. Abu Dhabi, Dubai). "
            "Not the country (UAE/United Arab Emirates). Not printed headings "
            "such as Place of Issue, Licensing Authority, سلطة الترخيص, or جهة الإصدار."
        ),
    )
    licence_issuing_authority: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Licensing authority / organization name if explicitly printed as an "
            "authority (not the place/city and not the country UAE). "
            "Never return headings such as Licensing Authority / سلطة الترخيص alone. "
            "Null if only a place or country is shown."
        ),
    )
    licence_traffic_code: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Driving Licence only: exact digit string beside an explicit "
            "'Traffic Code No.' / Traffic Code label on the licence (often the back). "
            "This is the person/licence traffic code — NOT the Mulkiya vehicle "
            "T.C. / Traffic File Number (use traffic_file_number for that). "
            "Preserve every digit as printed. Null if the label is absent."
        ),
    )

    # Vehicle / Mulkiya
    vehicle_owner: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Mulkiya only: vehicle Owner / Registered Owner name exactly as printed "
            "beside Owner / المالك (English and/or Arabic value). "
            "This is the assured/owner on the registration — not the Emirates ID "
            "holder unless the same text is printed as Owner. "
            "Null if the Owner label is absent. Never invent from other documents."
        ),
    )
    plate_raw: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Mulkiya only: the full Traffic Plate value exactly as printed on one "
            "line (e.g. T/62072 or code+number together). Preserve characters "
            "literally. Use this when code and number appear combined. "
            "Also fill plate_code / plate_number when those parts are clearly "
            "separable or separately labelled; never invent missing parts."
        ),
    )
    plate_number: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Mulkiya only: plate number digits (without category/code) when clearly "
            "separable or labelled as Traffic Plate No. / Plate No. / رقم اللوحة. "
            "If only a combined value like T/62072 is printed, put the full string in "
            "plate_raw and the numeric part here only when unambiguous. "
            "Never add, remove, or pad digits. "
            "Null if missing — do not use Licensing Authority / سلطة الترخيص codes, "
            "card serials, RTA helplines (800…), websites, or T.C. / Traffic File numbers."
        ),
    )
    plate_code: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Short plate category/code letter(s) or category shown with the plate "
            "(e.g. A, B, T, 1). Never put T.C. No., Traffic Code No., Traffic File "
            "Number, or full plate number digits here. If no separate plate code is "
            "printed, return null — do not invent one from another number."
        ),
    )
    registration_place: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Mulkiya only: place / emirate of registration when explicitly labelled "
            "(e.g. Dubai, Abu Dhabi, Place of Issue on registration). "
            "Null if absent — do not invent from authority codes."
        ),
    )
    chassis_number: OptionalText = Field(
        default_factory=OptionalText,
        description="Chassis / VIN number value, not the Chassis No. label.",
    )
    vehicle_make: OptionalText = Field(
        default_factory=OptionalText,
        description="Vehicle make/manufacturer value.",
    )
    vehicle_model: OptionalText = Field(
        default_factory=OptionalText,
        description="Vehicle model value.",
    )
    manufacturing_year: OptionalText = Field(
        default_factory=OptionalText,
        description="Manufacturing / model year value.",
    )
    registration_date: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Value beside Reg. Date / Registration Date / تاريخ التسجيل. "
            "Prefer YYYY-MM-DD when day, month, and year are unambiguous. "
            "Do not leave null when Reg. Date is clearly visible."
        ),
    )
    traffic_file_number: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "Mulkiya / vehicle registration only: exact digit string beside an "
            "explicit T.C. No. / Traffic File No. / رقم الملف المروري label on the "
            "vehicle document. Preserve every digit as printed — never add, remove, "
            "pad, or infer zeros. Keep as a string, not a number. "
            "Null if that label is missing. "
            "Do NOT use: Driving Licence Traffic Code No. (that belongs in "
            "licence_traffic_code); RTA phone/helpline numbers (800…); website "
            "numbers; Licensing Authority codes; plate numbers; plate codes; "
            "or card serials."
        ),
    )

    # --- Vehicle Clearance Certificate (customs) — Buy Insurance → VCC only ---
    vcc_card_number: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: value beside the 'Card No.' / رقم البطاقة label of a Vehicle "
            "Clearance Certificate Card. Exact digit string. NOT the Declaration No. "
            "and NOT the chassis. Null if the label is absent."
        ),
    )
    vcc_certificate_date: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the certificate HEADER 'Date' / التاريخ (top of the card). "
            "Reference only — it is NOT the Declaration Date."
        ),
    )
    vcc_declaration_number: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the declaration NUMBER beside 'Declaration No.' / رقم البيان "
            "الجمركي. Digits only — if the line prints 'NUMBER - DD/MM/YYYY', put only "
            "NUMBER here and the date in vcc_declaration_date. Not the Card No."
        ),
    )
    vcc_declaration_date: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the DATE printed on the Declaration No. line (after the "
            "declaration number). This is what Fidelity calls Custom Card Date. "
            "Never copy the certificate header Date here. Null if not printed there."
        ),
    )
    vcc_customs_center: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the emirate customs office line printed in the CENTRE of the "
            "header, under the federal authority title (Arabic 'جمارك <emirate>', "
            "e.g. جمارك أم القيوين, or English '<Emirate> Customs'). Copy it as "
            "printed. NOT the top-left logo text 'UAE Customs' and NOT the federal "
            "authority name. Null if no emirate line is printed."
        ),
    )
    vcc_issuer_email: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the issuing office email printed at the bottom of the card, "
            "exactly as printed (e.g. customs@uaqport.ae). Null if not printed."
        ),
    )
    vcc_vehicle_type: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: the full 'Vehicle Type' line exactly as printed "
            "(make - model - specification). Do not split or shorten."
        ),
    )
    vcc_color: OptionalText = Field(
        default_factory=OptionalText,
        description="VCC only: value beside 'Color' / اللون.",
    )
    vcc_engine_number: OptionalText = Field(
        default_factory=OptionalText,
        description="VCC only: value beside 'Engine No.' / رقم المحرك. Exact string.",
    )
    vcc_origin_country: OptionalText = Field(
        default_factory=OptionalText,
        description="VCC only: value beside 'Origin' / بلد الصنع.",
    )
    vcc_importer_owner: OptionalText = Field(
        default_factory=OptionalText,
        description=(
            "VCC only: value beside 'Importer or Owner' / المستورد/المالك. "
            "Reference only — never the insured person's name."
        ),
    )

    document_notes: str | None = None


CUSTOMER_FIELDS = (
    "name_en",
    "name_ar",
    "emirates_id_number",
    "date_of_birth",
    "nationality",
    "id_expiry",
    "gender",
)

LICENCE_FIELDS = (
    "licence_number",
    "licence_issue_date",
    "licence_expiry_date",
    "licence_place_of_issue",
    "licence_issuing_authority",
    "licence_traffic_code",
)

VEHICLE_FIELDS = (
    "vehicle_owner",
    "plate_raw",
    "plate_number",
    "plate_code",
    "registration_place",
    "chassis_number",
    "vehicle_make",
    "vehicle_model",
    "manufacturing_year",
    "registration_date",
    "traffic_file_number",
)

VCC_FIELDS = (
    "vcc_card_number",
    "vcc_certificate_date",
    "vcc_declaration_number",
    "vcc_declaration_date",
    "vcc_customs_center",
    "vcc_vehicle_type",
    "vcc_color",
    "vcc_engine_number",
    "vcc_origin_country",
    "vcc_importer_owner",
)

# Renewal field set — unchanged so Renewal extraction output/issues are identical.
ALL_EXTRACTED_FIELDS = CUSTOMER_FIELDS + LICENCE_FIELDS + VEHICLE_FIELDS
# Superset used by review/conflict code (VCC values are simply None on Renewal jobs).
ALL_FIELDS_WITH_VCC = ALL_EXTRACTED_FIELDS + VCC_FIELDS

# Vehicle fields a VCC document can supply directly (no Mulkiya needed).
VCC_VEHICLE_FIELDS = (
    "chassis_number",
    "vehicle_make",
    "vehicle_model",
    "manufacturing_year",
)

MULKIYA_CATEGORIES: frozenset[DocumentCategory] = frozenset(
    {
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    }
)

CATEGORY_FIELD_MAP: dict[DocumentCategory, tuple[str, ...]] = {
    DocumentCategory.emirates_id: CUSTOMER_FIELDS,
    DocumentCategory.driving_licence: LICENCE_FIELDS
    + ("name_en", "name_ar", "date_of_birth", "nationality"),
    DocumentCategory.mulkiya: VEHICLE_FIELDS,
    DocumentCategory.mulkiya_front: VEHICLE_FIELDS,
    DocumentCategory.mulkiya_back: VEHICLE_FIELDS,
    DocumentCategory.vcc: VCC_FIELDS + VCC_VEHICLE_FIELDS,
}

_MULKIYA_SOURCES = (
    DocumentCategory.mulkiya,
    DocumentCategory.mulkiya_front,
    DocumentCategory.mulkiya_back,
)

# Categories that can supply each field (used for missing-field explanations)
FIELD_SOURCE_CATEGORIES: dict[str, tuple[DocumentCategory, ...]] = {
    "name_en": (DocumentCategory.emirates_id,),
    "name_ar": (DocumentCategory.emirates_id,),
    "emirates_id_number": (DocumentCategory.emirates_id,),
    "date_of_birth": (DocumentCategory.emirates_id,),
    "nationality": (DocumentCategory.emirates_id,),
    "id_expiry": (DocumentCategory.emirates_id,),
    "gender": (DocumentCategory.emirates_id,),
    "licence_number": (DocumentCategory.driving_licence,),
    "licence_issue_date": (DocumentCategory.driving_licence,),
    "licence_expiry_date": (DocumentCategory.driving_licence,),
    "licence_place_of_issue": (DocumentCategory.driving_licence,),
    "licence_issuing_authority": (DocumentCategory.driving_licence,),
    "licence_traffic_code": (DocumentCategory.driving_licence,),
    "vehicle_owner": _MULKIYA_SOURCES,
    "plate_raw": _MULKIYA_SOURCES,
    "plate_number": _MULKIYA_SOURCES,
    "plate_code": _MULKIYA_SOURCES,
    "registration_place": _MULKIYA_SOURCES,
    "chassis_number": _MULKIYA_SOURCES + (DocumentCategory.vcc,),
    "vehicle_make": _MULKIYA_SOURCES + (DocumentCategory.vcc,),
    "vehicle_model": _MULKIYA_SOURCES + (DocumentCategory.vcc,),
    "manufacturing_year": _MULKIYA_SOURCES + (DocumentCategory.vcc,),
    "registration_date": _MULKIYA_SOURCES,
    "traffic_file_number": _MULKIYA_SOURCES,
    **{name: (DocumentCategory.vcc,) for name in VCC_FIELDS},
}

# Fields that are typically typed by users rather than read from these documents.
# None of the current extractable fields are purely manual; kept for Phase 3 readiness.
MANUAL_INPUT_FIELDS: frozenset[str] = frozenset()

# Source OCR conflicts on these fields must be resolved before confirmation.
CRITICAL_CONFLICT_FIELDS: frozenset[str] = frozenset(
    {
        "name_en",
        "emirates_id_number",
        "date_of_birth",
        "nationality",
        "licence_number",
        "licence_traffic_code",
        "vehicle_owner",
        "plate_number",
        "chassis_number",
        "vehicle_make",
        "vehicle_model",
        "manufacturing_year",
        "traffic_file_number",
        # VCC identifiers/dates that Fidelity's initial form requires.
        "vcc_card_number",
        "vcc_declaration_number",
        "vcc_declaration_date",
        "vcc_customs_center",
    }
)

# ---------------------------------------------------------------------------
# Auto-resolution priority: when multiple documents disagree on a field,
# pick the value from the highest-priority source automatically.
# Earlier entries in the tuple = higher priority.
# ---------------------------------------------------------------------------
FIELD_SOURCE_PRIORITY: dict[str, tuple[DocumentCategory, ...]] = {
    # Person identity — Emirates ID is the only source (required upload).
    "name_en": (DocumentCategory.emirates_id,),
    "name_ar": (DocumentCategory.emirates_id,),
    "date_of_birth": (DocumentCategory.emirates_id,),
    "nationality": (DocumentCategory.emirates_id,),
    # Emirates ID exclusive fields — only one source, no conflict possible.
    "emirates_id_number": (DocumentCategory.emirates_id,),
    "id_expiry": (DocumentCategory.emirates_id,),
    "gender": (DocumentCategory.emirates_id,),
    # Driving Licence exclusive fields.
    "licence_number": (DocumentCategory.driving_licence,),
    "licence_issue_date": (DocumentCategory.driving_licence,),
    "licence_expiry_date": (DocumentCategory.driving_licence,),
    "licence_place_of_issue": (DocumentCategory.driving_licence,),
    "licence_issuing_authority": (DocumentCategory.driving_licence,),
    "licence_traffic_code": (DocumentCategory.driving_licence,),
    # Vehicle fields — Mulkiya is authoritative; VCC supplies vehicle details
    # for Buy->VCC jobs where no Mulkiya is uploaded.
    "chassis_number": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
        DocumentCategory.vcc,
    ),
    "vehicle_make": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
        DocumentCategory.vcc,
    ),
    "vehicle_model": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
        DocumentCategory.vcc,
    ),
    "manufacturing_year": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
        DocumentCategory.vcc,
    ),
    # Mulkiya-only vehicle fields.
    "vehicle_owner": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "plate_raw": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "plate_number": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "plate_code": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "registration_place": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "registration_date": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
    "traffic_file_number": (
        DocumentCategory.mulkiya,
        DocumentCategory.mulkiya_front,
        DocumentCategory.mulkiya_back,
    ),
}

CATEGORY_LABELS: dict[DocumentCategory, str] = {
    DocumentCategory.emirates_id: "Emirates ID",
    DocumentCategory.driving_licence: "Driving Licence",
    DocumentCategory.mulkiya: "Mulkiya",
    DocumentCategory.mulkiya_front: "Mulkiya",
    DocumentCategory.mulkiya_back: "Mulkiya",
    DocumentCategory.vcc: "Vehicle Clearance Certificate (VCC)",
    DocumentCategory.other: "Other",
}


class FieldProvenance(BaseModel):
    field: str
    value: str | None = None
    source_document_id: str | None = None
    source_category: DocumentCategory | None = None
    issue: IssueKind | Literal["none"] = "missing"
    reason: FieldReason = "document_not_uploaded"
    issue_detail: str | None = None


class ConflictCandidate(BaseModel):
    """One OCR reading that participates in a multi-document field conflict."""

    value: str
    document_id: str
    category: DocumentCategory | None = None


class ExtractionIssue(BaseModel):
    field: str
    kind: IssueKind
    detail: str
    reason: FieldReason | None = None
    document_ids: list[str] = Field(default_factory=list)
    candidates: list[ConflictCandidate] = Field(default_factory=list)


class CustomerFieldsOut(BaseModel):
    name_en: str | None = None
    name_ar: str | None = None
    emirates_id_number: str | None = None
    date_of_birth: str | None = None
    nationality: str | None = None
    id_expiry: str | None = None
    gender: str | None = None


class DrivingLicenceFieldsOut(BaseModel):
    licence_number: str | None = None
    licence_issue_date: str | None = None
    licence_expiry_date: str | None = None
    licence_place_of_issue: str | None = None
    licence_issuing_authority: str | None = None
    licence_traffic_code: str | None = None


class VehicleFieldsOut(BaseModel):
    vehicle_owner: str | None = None
    plate_raw: str | None = None
    plate_number: str | None = None
    plate_code: str | None = None
    registration_place: str | None = None
    chassis_number: str | None = None
    vehicle_make: str | None = None
    vehicle_model: str | None = None
    manufacturing_year: str | None = None
    registration_date: str | None = None
    traffic_file_number: str | None = None


class VccFieldsOut(BaseModel):
    """Vehicle Clearance Certificate values — kept separate from Mulkiya vehicle data.

    ``vcc_declaration_date`` (not ``vcc_certificate_date``) feeds Fidelity's
    Custom Card Date. Card Number and Declaration Number are distinct values.
    """

    vcc_card_number: str | None = None
    vcc_certificate_date: str | None = None
    vcc_declaration_number: str | None = None
    vcc_declaration_date: str | None = None
    vcc_customs_center: str | None = None
    vcc_vehicle_type: str | None = None
    vcc_color: str | None = None
    vcc_engine_number: str | None = None
    vcc_origin_country: str | None = None
    vcc_importer_owner: str | None = None


class ExtractionOut(BaseModel):
    customer: CustomerFieldsOut
    driving_licence: DrivingLicenceFieldsOut
    vehicle: VehicleFieldsOut
    vcc: VccFieldsOut = Field(default_factory=VccFieldsOut)
    fields: list[FieldProvenance]
    issues: list[ExtractionIssue]
    model: str
    extracted_at: datetime
    skipped_documents: list[str] = Field(default_factory=list)
