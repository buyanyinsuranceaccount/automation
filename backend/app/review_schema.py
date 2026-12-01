"""Shared review payload, validation, and conflict models (Phase 3)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.extraction_schema import (
    ALL_EXTRACTED_FIELDS,
    ALL_FIELDS_WITH_VCC,
    CATEGORY_LABELS,
    CRITICAL_CONFLICT_FIELDS,
    CUSTOMER_FIELDS,
    LICENCE_FIELDS,
    VCC_FIELDS,
    VEHICLE_FIELDS,
    CustomerFieldsOut,
    DrivingLicenceFieldsOut,
    ExtractionOut,
    VccFieldsOut,
    VehicleFieldsOut,
)
from app.insurance_types import coerce_insurance_type, normalize_emirate_option
from app.models import DocumentCategory, InsuranceType

ReviewStatus = Literal["draft", "confirmed"]
ConflictKind = Literal["manual_vs_extracted", "source_conflict"]

# Shared (insurer-agnostic) minimum for confirmation — not portal-specific.
# vehicle_make / vehicle_model are optional here: Fidelity autofills after chassis
# entry; Sukoon still requires them via insurer dry-run mappings.
SHARED_REQUIRED_FIELDS: tuple[str, ...] = (
    "name_en",
    "emirates_id_number",
    "date_of_birth",
    "nationality",
    "licence_number",
    "plate_number",
    "chassis_number",
    "manufacturing_year",
)

# Buy -> VCC minimum for confirmation. No plate / Mulkiya / registration year:
# the chassis comes straight from the VCC and make/model/year are optional because
# OCR or Fidelity autofill supplies them. Card No., Declaration Date and Customs
# Center are Fidelity's required initial-form values and stay operator-editable.
SHARED_REQUIRED_FIELDS_VCC: tuple[str, ...] = (
    "name_en",
    "emirates_id_number",
    "date_of_birth",
    "nationality",
    "licence_number",
    "chassis_number",
    "vcc_card_number",
    "vcc_declaration_date",
    "vcc_customs_center",
)
# Operator-entered fields (AdditionalInsuranceInfo attributes) required before a
# quotation, per flow. Everything else in the additional section is optional.
REQUIRED_ADDITIONAL_FIELDS: tuple[str, ...] = (
    "phone",
    "email",
    "years_without_claim",
    "vehicle_modifications",  # "Vehicle modified" Yes / No
)
REQUIRED_ADDITIONAL_FIELDS_VCC: tuple[str, ...] = (
    "phone",
    "email",
    "first_registration_date",
    "has_valid_insurance",
    "previous_policy_type",
    "years_without_claim",
    "vehicle_modifications",  # "Vehicle modified" Yes / No
)
# Pseudo-field reported when the operator has not picked Emirates To Register.
EMIRATES_TO_REGISTER_FIELD = "emirates_to_register"


def required_additional_fields(
    insurance_type: "InsuranceType | str | None" = None,
) -> tuple[str, ...]:
    if coerce_insurance_type(insurance_type) == InsuranceType.buy_vcc:
        return REQUIRED_ADDITIONAL_FIELDS_VCC
    return REQUIRED_ADDITIONAL_FIELDS


class AdditionalInsuranceInfo(BaseModel):
    """Information typically provided by the user, not read from ID/Mulkiya docs.

    New Sukoon/Fidelity preparation fields are optional for shared review confirm.
    Insurer-specific requirements are enforced in dry-run adapters only.
    """

    phone: str | None = None
    email: str | None = None
    mileage: str | None = None
    vehicle_value: str | None = None
    accident_history: str | None = None
    claims_history: str | None = None
    # Free-text preference only — never auto-selected
    coverage_preference: str | None = None
    # Optional editable name parts (suggested from name_en; not verified by default)
    first_name: str | None = None
    last_name: str | None = None
    name_parts_verified: bool = False
    gender: str | None = None
    policyholder_type: str | None = None
    registration_region: str | None = None
    gcc_specification: str | None = None
    vehicle_modifications: str | None = None
    uae_driving_experience: str | None = None
    home_country_driving_experience: str | None = None
    previous_insurance: str | None = None
    # Operator-recorded portal variant choice — never auto-looked-up
    vehicle_variant: str | None = None
    # Operator/verified — Fidelity "No. of Years Without Claim"
    years_without_claim: str | None = None
    # Buy -> VCC (Fidelity Basic Information). Operator-entered; never inferred.
    # Date of First Registration (YYYY-MM-DD or DD/MM/YYYY).
    first_registration_date: str | None = None
    # "Do you have a valid insurance policy currently?" -> "yes" | "no"
    has_valid_insurance: str | None = None
    # "Previous Policy Type" -> "Motor Comprehensive" | "Motor Third Party Liability"
    previous_policy_type: str | None = None
    # Fidelity "Agency Type" (agency repair) -> "yes" | "no". Mandatory on the portal.
    agency_repair: str | None = None


class ReviewConflictCandidate(BaseModel):
    value: str
    source_document_id: str | None = None
    source_category: str | None = None
    source_label: str | None = None


class ReviewConflict(BaseModel):
    field: str
    reviewed_value: str | None = None
    extracted_value: str | None = None
    acknowledged: bool = False
    kind: ConflictKind = "manual_vs_extracted"
    critical: bool = False
    candidates: list[ReviewConflictCandidate] = Field(default_factory=list)
    candidate_fingerprint: str | None = None


class ReviewPayload(BaseModel):
    customer: CustomerFieldsOut = Field(default_factory=CustomerFieldsOut)
    driving_licence: DrivingLicenceFieldsOut = Field(
        default_factory=DrivingLicenceFieldsOut
    )
    vehicle: VehicleFieldsOut = Field(default_factory=VehicleFieldsOut)
    # Vehicle Clearance Certificate values (Buy -> VCC). Empty on Renewal jobs.
    vcc: VccFieldsOut = Field(default_factory=VccFieldsOut)
    additional: AdditionalInsuranceInfo = Field(
        default_factory=AdditionalInsuranceInfo
    )


class ReviewOut(BaseModel):
    status: ReviewStatus
    payload: ReviewPayload
    conflicts: list[ReviewConflict] = Field(default_factory=list)
    confirmed_at: datetime | None = None
    updated_at: datetime | None = None
    source_extraction_at: datetime | None = None


class ReviewSaveRequest(BaseModel):
    payload: ReviewPayload
    # Optional acknowledgements for extraction conflicts after re-extract
    acknowledged_fields: list[str] = Field(default_factory=list)


def _norm(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split()).strip()
    return cleaned or None


def get_nested_value(payload: ReviewPayload, field: str) -> str | None:
    if field in CUSTOMER_FIELDS:
        return _norm(getattr(payload.customer, field))
    if field in LICENCE_FIELDS:
        return _norm(getattr(payload.driving_licence, field))
    if field in VEHICLE_FIELDS:
        return _norm(getattr(payload.vehicle, field))
    if field in VCC_FIELDS:
        return _norm(getattr(payload.vcc, field))
    return None


def set_nested_value(payload: ReviewPayload, field: str, value: str | None) -> None:
    cleaned = _norm(value)
    if field in CUSTOMER_FIELDS:
        setattr(payload.customer, field, cleaned)
    elif field in LICENCE_FIELDS:
        setattr(payload.driving_licence, field, cleaned)
    elif field in VEHICLE_FIELDS:
        setattr(payload.vehicle, field, cleaned)
    elif field in VCC_FIELDS:
        setattr(payload.vcc, field, cleaned)


def extraction_value_map(extraction: ExtractionOut) -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    for field in ALL_FIELDS_WITH_VCC:
        values[field] = get_nested_value(
            ReviewPayload(
                customer=extraction.customer,
                driving_licence=extraction.driving_licence,
                vehicle=extraction.vehicle,
                vcc=extraction.vcc,
            ),
            field,
        )
    # Prefer provenance list when present (handles conflict-null customer blocks)
    for item in extraction.fields:
        if item.field in ALL_FIELDS_WITH_VCC:
            values[item.field] = _norm(item.value)
    return values


def suggest_name_parts(name_en: str | None) -> tuple[str | None, str | None]:
    """
    Suggest first/last from a full English name.

    Not verified — callers must leave name_parts_verified=False until an operator confirms.
    """
    cleaned = _norm(name_en)
    if not cleaned:
        return None, None
    parts = cleaned.split(" ", 1)
    first = parts[0] or None
    last = parts[1] if len(parts) > 1 else None
    return first, last


def apply_name_part_suggestions(payload: ReviewPayload) -> None:
    """Fill empty first/last from name_en without marking them verified."""
    add = payload.additional
    if add.first_name and add.last_name:
        return
    first, last = suggest_name_parts(payload.customer.name_en)
    if not add.first_name and first:
        add.first_name = first
        add.name_parts_verified = False
    if not add.last_name and last:
        add.last_name = last
        add.name_parts_verified = False


def apply_gender_suggestion(payload: ReviewPayload) -> None:
    """
    Prefill additional.gender from OCR customer.gender when empty.

    Never overwrites an existing operator value. Does not invent gender.
    """
    if payload.additional.gender:
        return
    extracted = _norm(payload.customer.gender)
    if extracted in {"male", "female"}:
        payload.additional.gender = extracted


def apply_registration_region_suggestion(payload: ReviewPayload) -> None:
    """Prefill additional.registration_region from Mulkiya registration_place when empty."""
    if payload.additional.registration_region:
        return
    place = _norm(payload.vehicle.registration_place)
    if place:
        payload.additional.registration_region = place


def normalize_additional(add: AdditionalInsuranceInfo) -> AdditionalInsuranceInfo:
    """Normalize optional additional fields (shared confirm does not require them)."""
    add.phone = _norm(add.phone)
    add.email = _norm(add.email)
    add.mileage = _norm(add.mileage)
    add.vehicle_value = _norm(add.vehicle_value)
    add.accident_history = _norm(add.accident_history)
    add.claims_history = _norm(add.claims_history)
    add.coverage_preference = _norm(add.coverage_preference)
    add.first_name = _norm(add.first_name)
    add.last_name = _norm(add.last_name)
    add.gender = _norm(add.gender)
    add.policyholder_type = _norm(add.policyholder_type)
    add.registration_region = _norm(add.registration_region)
    add.gcc_specification = _norm(add.gcc_specification)
    add.vehicle_modifications = _norm(add.vehicle_modifications)
    add.uae_driving_experience = _norm(add.uae_driving_experience)
    add.home_country_driving_experience = _norm(add.home_country_driving_experience)
    add.previous_insurance = _norm(add.previous_insurance)
    add.vehicle_variant = _norm(add.vehicle_variant)
    add.years_without_claim = _norm(add.years_without_claim)
    add.first_registration_date = _norm(add.first_registration_date)
    add.has_valid_insurance = _norm(add.has_valid_insurance)
    add.previous_policy_type = _norm(add.previous_policy_type)
    add.agency_repair = _norm(add.agency_repair)
    add.name_parts_verified = bool(add.name_parts_verified)
    return add


def payload_from_extraction(extraction: ExtractionOut) -> ReviewPayload:
    values = extraction_value_map(extraction)
    payload = ReviewPayload()
    for field in ALL_FIELDS_WITH_VCC:
        set_nested_value(payload, field, values.get(field))
    apply_name_part_suggestions(payload)
    apply_gender_suggestion(payload)
    apply_registration_region_suggestion(payload)
    return payload


def shared_required_fields(
    insurance_type: InsuranceType | str | None = None,
) -> tuple[str, ...]:
    if coerce_insurance_type(insurance_type) == InsuranceType.buy_vcc:
        return SHARED_REQUIRED_FIELDS_VCC
    return SHARED_REQUIRED_FIELDS


def validate_shared_schema(
    payload: ReviewPayload,
    insurance_type: InsuranceType | str | None = None,
) -> list[str]:
    """Return list of missing shared required field names.

    Renewal (default) behaviour is unchanged. For Buy -> VCC the required set is
    ``SHARED_REQUIRED_FIELDS_VCC`` plus an operator-selected Emirates To Register.
    """
    kind = coerce_insurance_type(insurance_type)
    missing: list[str] = []
    for field in shared_required_fields(kind):
        if not get_nested_value(payload, field):
            missing.append(field)
    for field in required_additional_fields(kind):
        value = _norm(getattr(payload.additional, field, None))
        if field == "vehicle_modifications":
            value = value if value and value.casefold() in {"yes", "no"} else None
        if not value:
            missing.append(field)
    if kind == InsuranceType.buy_vcc:
        if not normalize_emirate_option(payload.additional.registration_region):
            missing.append(EMIRATES_TO_REGISTER_FIELD)
    return missing


def _category_label(category: DocumentCategory | str | None) -> str | None:
    if category is None:
        return None
    if isinstance(category, DocumentCategory):
        return CATEGORY_LABELS.get(category, category.value)
    try:
        return CATEGORY_LABELS.get(DocumentCategory(category), category)
    except ValueError:
        return category.replace("_", " ")


def candidate_fingerprint(candidates: list[ReviewConflictCandidate]) -> str:
    parts = sorted(
        f"{c.source_document_id or ''}|{(c.value or '').casefold()}"
        for c in candidates
    )
    return "|".join(parts)


def build_review_conflicts(
    extraction: ExtractionOut,
    payload: ReviewPayload,
    previous: list[ReviewConflict] | None = None,
) -> list[ReviewConflict]:
    """
    Build review conflicts from:
    - critical multi-document OCR source conflicts
    - manual reviewed value vs new extracted value
    """
    previous_by_field = {c.field: c for c in (previous or [])}
    extracted = extraction_value_map(extraction)
    conflicts: list[ReviewConflict] = []
    source_conflict_fields: set[str] = set()

    for issue in extraction.issues:
        if issue.kind != "conflict":
            continue
        if issue.field not in CRITICAL_CONFLICT_FIELDS:
            continue
        # Auto-resolved conflicts (reason="ok") do not need operator acknowledgement.
        if issue.reason == "ok":
            continue

        candidates = [
            ReviewConflictCandidate(
                value=c.value,
                source_document_id=c.document_id,
                source_category=c.category.value if c.category else None,
                source_label=_category_label(c.category),
            )
            for c in issue.candidates
        ]
        fingerprint = candidate_fingerprint(candidates)
        reviewed = get_nested_value(payload, issue.field)
        prev = previous_by_field.get(issue.field)
        same_sources = (
            prev is not None
            and prev.kind == "source_conflict"
            and prev.candidate_fingerprint == fingerprint
        )
        acknowledged = bool(same_sources and prev.acknowledged and reviewed)
        conflicts.append(
            ReviewConflict(
                field=issue.field,
                reviewed_value=reviewed,
                extracted_value=None,
                acknowledged=acknowledged,
                kind="source_conflict",
                critical=True,
                candidates=candidates,
                candidate_fingerprint=fingerprint,
            )
        )
        source_conflict_fields.add(issue.field)

    for field in ALL_FIELDS_WITH_VCC:
        if field in source_conflict_fields:
            continue
        reviewed_val = get_nested_value(payload, field)
        extracted_val = extracted.get(field)
        if reviewed_val is None or extracted_val is None:
            continue
        if reviewed_val.casefold() == extracted_val.casefold():
            continue

        fingerprint = f"extracted:{(extracted_val or '').casefold()}"
        prev = previous_by_field.get(field)
        same_extracted = (
            prev is not None
            and prev.kind == "manual_vs_extracted"
            and prev.candidate_fingerprint == fingerprint
        )
        conflicts.append(
            ReviewConflict(
                field=field,
                reviewed_value=reviewed_val,
                extracted_value=extracted_val,
                acknowledged=bool(same_extracted and prev.acknowledged),
                kind="manual_vs_extracted",
                critical=field in CRITICAL_CONFLICT_FIELDS,
                candidates=[
                    ReviewConflictCandidate(
                        value=extracted_val,
                        source_label="Latest extraction",
                    )
                ],
                candidate_fingerprint=fingerprint,
            )
        )

    return conflicts


def unresolved_conflict_fields(
    conflicts: list[ReviewConflict],
    payload: ReviewPayload,
) -> list[str]:
    """Fields that still block confirmation."""
    unresolved: list[str] = []
    for conflict in conflicts:
        value = get_nested_value(payload, conflict.field)
        if conflict.kind == "source_conflict" and conflict.critical:
            if not conflict.acknowledged or not value:
                unresolved.append(conflict.field)
            continue
        if not conflict.acknowledged:
            unresolved.append(conflict.field)
    return unresolved
