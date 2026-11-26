"""
Sukoon motor quotation adapter — Phase 4A dry-run mapping only.

Recording begins after authentication; login/OTP are not verified.
No Playwright selectors or fabricated quotation results.
"""

from __future__ import annotations

import logging

from app.automation.base import InsurerAdapter
from app.automation.schemas import (
    DryRunValidationResult,
    FieldAvailability,
    FieldMappingDefinition,
    InsurerId,
    MappedFieldStatus,
    MappingSection,
    MappingVerification,
)
from app.review_schema import ReviewPayload

logger = logging.getLogger(__name__)

# Logical mapping intents only. portal_field_intent is NOT a DOM selector.
SUKOON_FIELD_MAPPINGS: tuple[FieldMappingDefinition, ...] = (
    FieldMappingDefinition(
        mapping_id="sk.initial.product_line",
        section=MappingSection.initial_quotation,
        case_field=None,
        portal_field_intent="Start Motor Quote workflow",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Authenticated portal entry and navigation are unverified.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.policyholder_type",
        section=MappingSection.customer,
        case_field="additional.policyholder_type",
        portal_field_intent="Customer type: Individual or Corporate",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never auto-default; operator must choose.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.first_name",
        section=MappingSection.customer,
        case_field="additional.first_name",
        portal_field_intent="Customer first name",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes=(
            "May be suggested by splitting customer.name_en. Suggestion is not verified; "
            "operator must edit/confirm and set name_parts_verified before live use."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.last_name",
        section=MappingSection.customer,
        case_field="additional.last_name",
        portal_field_intent="Customer last name",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes=(
            "May be suggested by splitting customer.name_en. Suggestion is not verified; "
            "operator must edit/confirm and set name_parts_verified before live use."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.nationality",
        section=MappingSection.customer,
        case_field="customer.nationality",
        portal_field_intent="Nationality",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Portal dropdown codes/labels unverified.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.date_of_birth",
        section=MappingSection.customer,
        case_field="customer.date_of_birth",
        portal_field_intent="Date of birth",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Portal date format unverified.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.gender",
        section=MappingSection.customer,
        case_field="additional.gender",
        portal_field_intent="Gender",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Not inferred from OCR. Never auto-select.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.phone",
        section=MappingSection.customer,
        case_field="additional.phone",
        portal_field_intent="Mobile number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.email",
        section=MappingSection.customer,
        case_field="additional.email",
        portal_field_intent="Email address",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.emirates_id_number",
        section=MappingSection.customer,
        case_field="customer.emirates_id_number",
        portal_field_intent="Emirates ID number (if requested)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="Optional reuse until live portal confirms requirement.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.customer.name_ar",
        section=MappingSection.customer,
        case_field="customer.name_ar",
        portal_field_intent="Arabic name (if requested)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.chassis_number",
        section=MappingSection.vehicle,
        case_field="vehicle.chassis_number",
        portal_field_intent="Chassis / VIN number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.make",
        section=MappingSection.vehicle,
        case_field="vehicle.vehicle_make",
        portal_field_intent="Vehicle make",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Portal make catalogue unverified.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.model",
        section=MappingSection.vehicle,
        case_field="vehicle.vehicle_model",
        portal_field_intent="Vehicle model",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.year",
        section=MappingSection.vehicle,
        case_field="vehicle.manufacturing_year",
        portal_field_intent="Manufacturing / model year",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.variant",
        section=MappingSection.vehicle,
        case_field="additional.vehicle_variant",
        portal_field_intent="Vehicle specification / variant from portal lookup",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes=(
            "Operator records the portal-selected variant. Never invent a lookup result."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.value",
        section=MappingSection.vehicle,
        case_field="additional.vehicle_value",
        portal_field_intent="Vehicle insured value",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.registration_region",
        section=MappingSection.vehicle,
        case_field="additional.registration_region",
        portal_field_intent="Registration emirate / region",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.gcc_specification",
        section=MappingSection.vehicle,
        case_field="additional.gcc_specification",
        portal_field_intent="GCC specifications",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never auto-infer.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.modifications",
        section=MappingSection.vehicle,
        case_field="additional.vehicle_modifications",
        portal_field_intent="Vehicle modifications declaration",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never auto-infer.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.plate_number",
        section=MappingSection.vehicle,
        case_field="vehicle.plate_number",
        portal_field_intent="Traffic plate number (if requested)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="sk.vehicle.traffic_file_number",
        section=MappingSection.vehicle,
        case_field="vehicle.traffic_file_number",
        fallback_case_fields=["driving_licence.licence_traffic_code"],
        portal_field_intent="Traffic file / traffic code (if requested)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "Prefers Mulkiya vehicle T.C. / Traffic File No. "
            "May use labelled Driving Licence Traffic Code No. only as fallback."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="sk.driver.uae_experience",
        section=MappingSection.driving_licence,
        case_field="additional.uae_driving_experience",
        portal_field_intent="Local UAE driving experience",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="sk.driver.home_country_experience",
        section=MappingSection.driving_licence,
        case_field="additional.home_country_driving_experience",
        portal_field_intent="Home-country driving experience",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
        notes="Required only when portal asks; keep optional until verified.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.licence.number",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_number",
        portal_field_intent="Driving licence number (if requested)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="sk.declarations.previous_insurance",
        section=MappingSection.declarations,
        case_field="additional.previous_insurance",
        portal_field_intent="Previous insurance details",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never fabricate previous insurer answers.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.declarations.claims_history",
        section=MappingSection.declarations,
        case_field="additional.claims_history",
        portal_field_intent="Previous claims / no-claim declarations",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never auto-answer claims declarations.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.coverage.selection",
        section=MappingSection.coverage,
        case_field="additional.coverage_preference",
        portal_field_intent="Comprehensive or Third Party Liability (TPL) selection",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Never auto-pick Comprehensive vs TPL. Operator must choose.",
    ),
    FieldMappingDefinition(
        mapping_id="sk.output.quotation",
        section=MappingSection.coverage,
        case_field=None,
        portal_field_intent="Capture quotation number, premium, and downloadable PDF if available",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="Output-only. Never fabricate; capture from live portal in Phase 4B.",
    ),
)

_NAME_PART_MAPPING_IDS = frozenset(
    {"sk.customer.first_name", "sk.customer.last_name"}
)


class SukoonAdapter(InsurerAdapter):
    insurer_id = InsurerId.sukoon
    display_name = "Sukoon"
    portal_url = None

    adapter_configured = True
    browser_automation_implemented = False

    def field_mapping_definitions(self) -> list[FieldMappingDefinition]:
        return list(SUKOON_FIELD_MAPPINGS)

    def assess_mapping(
        self,
        definition: FieldMappingDefinition,
        payload: ReviewPayload,
    ) -> MappedFieldStatus:
        status = super().assess_mapping(definition, payload)
        if definition.mapping_id not in _NAME_PART_MAPPING_IDS:
            return status

        # Suggested splits are not trusted until the operator verifies them.
        if status.value_present and not payload.additional.name_parts_verified:
            return MappedFieldStatus(
                mapping_id=status.mapping_id,
                section=status.section,
                case_field=status.case_field,
                portal_field_intent=status.portal_field_intent,
                verification=status.verification,
                availability=FieldAvailability.manual_input_required,
                value_present=False,
                required_for_live=status.required_for_live,
                typically_manual=True,
                notes=(
                    (status.notes or "")
                    + " Name parts are present but not operator-verified "
                    "(name_parts_verified=false)."
                ).strip(),
            )
        return status

    def validate_pre_submission(
        self,
        *,
        job_id: str,
        payload: ReviewPayload,
        review_confirmed: bool,
        insurance_type: str | None = None,
    ) -> DryRunValidationResult:
        logger.info(
            "Sukoon dry-run validation job_id=%s review_confirmed=%s",
            job_id,
            review_confirmed,
        )
        assessed = [
            self.assess_mapping(definition, payload)
            for definition in self.field_mapping_definitions()
        ]
        extra_blockers: list[str] = []
        if str(insurance_type or "") == "buy_vcc":
            extra_blockers.append(
                "Sukoon does not support Buy Insurance → VCC. "
                "Use Fidelity United for VCC jobs."
            )
        if (
            payload.additional.first_name
            and payload.additional.last_name
            and not payload.additional.name_parts_verified
        ):
            extra_blockers.append(
                "First/last name are suggested or entered but not verified. "
                "Confirm name_parts_verified before Sukoon live automation."
            )
        return self.build_dry_run_result(
            job_id=job_id,
            payload=payload,
            review_confirmed=review_confirmed,
            assessed=assessed,
            extra_blockers=extra_blockers,
        )
