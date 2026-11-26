"""
Fidelity United (insure.fidelityunited.ae) adapter.

Phase 4A: dry-run mapping validation.
Phase 4B: Basic Information test automation (verified selectors) via dedicated
endpoint — stops before Next; Submit/Print/Pay remain hard-disabled.
Full quotation execution remains NotImplemented.

Confirmed client workflow (screen recording):
Login → Motor → New Quotation → Renew → Individual → initial form →
Basic Information → Plan Details → Additional Details → Submit Quotation →
Summary → Print Documents → Motor Quotation PDF.

Field sources (confirmed):
- Emirates ID + DOB: Emirates ID
- Place of registration, plate code/number, Dubai TCF: Mulkiya Front
- Assured Name: vehicle Owner on Mulkiya Front
- Nationality: Driving Licence (conflict review if documents disagree)
- Chassis/VIN: Mulkiya Back
- Mobile/email, gender, years without claim: operator/verified
- Plan selection: explicit only — never assume coverage/add-ons

No invented CSS/XPath selectors. Submit Quotation ≠ policy issuance ≠ payment.
"""

from __future__ import annotations

import logging

from app.automation.base import InsurerAdapter, resolve_case_field, resolve_mapping_value
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.navigation import build_fidelity_navigation_plan
from app.automation.fidelity.runtime import FidelityBrowserFoundation
from app.automation.fidelity.vcc_selectors import FIDELITY_VCC_WORKFLOW_STAGES
from app.automation.fidelity.vcc_workflow import vcc_live_blockers
from app.config import get_settings
from app.insurance_types import normalize_emirate_option
from app.automation.schemas import (
    DryRunValidationResult,
    FieldMappingDefinition,
    InsurerId,
    MappingSection,
    MappingVerification,
    QuotationResult,
)
from app.review_schema import ReviewPayload

logger = logging.getLogger(__name__)

# Default URL; runtime portal_url prefers FIDELITY_PORTAL_URL from settings.
PORTAL_URL = "https://insure.fidelityunited.ae/"

# Ordered stage intents only — NOT DOM selectors or click scripts.
FIDELITY_WORKFLOW_STAGES: tuple[str, ...] = (
    "login",
    "motor",
    "new_quotation",
    "renew",
    "individual",
    "initial_form",
    "basic_information",
    "plan_details",
    "additional_details",
    "submit_quotation",
    "summary",
    "print_documents",
    "motor_quotation_pdf",
)

# Logical mapping intents only. portal_field_intent is NOT a DOM selector.
FIDELITY_FIELD_MAPPINGS: tuple[FieldMappingDefinition, ...] = (
    # --- Initial quotation details ---
    FieldMappingDefinition(
        mapping_id="fu.initial.product_line",
        section=MappingSection.initial_quotation,
        case_field=None,
        portal_field_intent="Motor → New Quotation → Renew (vs new business)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes=(
            "Confirmed workflow uses Renew for individual motor. "
            "Basic Info test uses verified selectors (#p-reg / #opt-ind)."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.initial.policyholder_type",
        section=MappingSection.initial_quotation,
        case_field="additional.policyholder_type",
        fallback_case_fields=[],
        portal_field_intent="Individual vs company policyholder selection",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Recording uses Individual; portal option text unverified.",
    ),
    # --- Customer / assured ---
    FieldMappingDefinition(
        mapping_id="fu.customer.assured_name",
        section=MappingSection.customer,
        case_field="vehicle.vehicle_owner",
        fallback_case_fields=["customer.name_en"],
        portal_field_intent="Assured name (Mulkiya vehicle Owner)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes=(
            "Prefers Mulkiya Owner (vehicle_owner). Falls back to customer.name_en "
            "only when owner is empty — operator should verify they match."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.name_en",
        section=MappingSection.customer,
        case_field="customer.name_en",
        portal_field_intent="Customer / Emirates ID English name (if portal asks separately)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="Distinct from Assured Name when Owner ≠ ID holder.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.name_ar",
        section=MappingSection.customer,
        case_field="customer.name_ar",
        portal_field_intent="Customer full name (Arabic)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.emirates_id_number",
        section=MappingSection.customer,
        case_field="customer.emirates_id_number",
        portal_field_intent="Emirates ID number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Source: Emirates ID document.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.date_of_birth",
        section=MappingSection.customer,
        case_field="customer.date_of_birth",
        portal_field_intent="Date of birth",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Source: Emirates ID. Portal date format unverified.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.nationality",
        section=MappingSection.customer,
        case_field="customer.nationality",
        portal_field_intent="Nationality",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes=(
            "Prefer Driving Licence nationality; existing OCR conflict review applies "
            "when Emirates ID disagrees."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.id_expiry",
        section=MappingSection.customer,
        case_field="customer.id_expiry",
        portal_field_intent="Emirates ID expiry date",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.gender",
        section=MappingSection.customer,
        case_field="additional.gender",
        portal_field_intent="Gender",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
        notes="Operator-verified; may be prefilled from Emirates ID Sex when clear.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.phone",
        section=MappingSection.customer,
        case_field="additional.phone",
        portal_field_intent="Mobile / contact phone",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.customer.email",
        section=MappingSection.customer,
        case_field="additional.email",
        portal_field_intent="Email address",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    # --- Driving licence ---
    FieldMappingDefinition(
        mapping_id="fu.licence.number",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_number",
        portal_field_intent="Driving licence number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.licence.issue_date",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_issue_date",
        portal_field_intent="Driving licence issue date",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.licence.expiry_date",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_expiry_date",
        portal_field_intent="Driving licence expiry date",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.licence.place_of_issue",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_place_of_issue",
        portal_field_intent="Licence place of issue (city / emirate)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.licence.issuing_authority",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_issuing_authority",
        portal_field_intent="Licence issuing authority organization",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    # --- Vehicle / Mulkiya ---
    FieldMappingDefinition(
        mapping_id="fu.vehicle.plate_raw",
        section=MappingSection.vehicle,
        case_field="vehicle.plate_raw",
        portal_field_intent="Original combined plate as printed (reference)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="Preserve e.g. T/62072; portal usually wants separate code + number.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.plate_code",
        section=MappingSection.vehicle,
        case_field="vehicle.plate_code",
        portal_field_intent="Vehicle plate code / category (separate portal field)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes=(
            "Fidelity uses separate Plate Code and Plate Number. "
            "May be derived from plate_raw only when the split is unambiguous."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.plate_number",
        section=MappingSection.vehicle,
        case_field="vehicle.plate_number",
        portal_field_intent="Vehicle plate number (separate portal field)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Numeric/part after code when split; never invent from authority codes.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.chassis_number",
        section=MappingSection.vehicle,
        case_field="vehicle.chassis_number",
        portal_field_intent="Chassis / VIN number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Source: Mulkiya Back. Portal may autofill other vehicle fields after entry.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.make",
        section=MappingSection.vehicle,
        case_field="vehicle.vehicle_make",
        portal_field_intent="Vehicle make",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "Prefer portal autofill after chassis. If Mulem fails, use verified OCR "
            "Make when available; never invent. Not required for shared review confirm."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.model",
        section=MappingSection.vehicle,
        case_field="vehicle.vehicle_model",
        portal_field_intent="Vehicle model",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "Prefer portal autofill after chassis. If Mulem fails, use verified OCR "
            "Model when available; never invent. Not required for shared review confirm."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.year",
        section=MappingSection.vehicle,
        case_field="vehicle.manufacturing_year",
        portal_field_intent="Manufacturing / model year",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="May populate after chassis; OCR year preserved when present.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.registration_date",
        section=MappingSection.vehicle,
        case_field="vehicle.registration_date",
        portal_field_intent="Registration date",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.registration_region",
        section=MappingSection.vehicle,
        case_field="additional.registration_region",
        fallback_case_fields=["vehicle.registration_place"],
        portal_field_intent="Place of registration / emirate",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Confirmed source: Mulkiya Front; may be OCR'd into registration_place.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.traffic_file_number",
        section=MappingSection.vehicle,
        case_field="vehicle.traffic_file_number",
        fallback_case_fields=["driving_licence.licence_traffic_code"],
        portal_field_intent="Dubai TCF / traffic file number",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes=(
            "Confirmed source: Mulkiya Front T.C. / Traffic File. "
            "DL Traffic Code is fallback only."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.mileage",
        section=MappingSection.vehicle,
        case_field="additional.mileage",
        portal_field_intent="Current mileage / odometer",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.vehicle.value",
        section=MappingSection.vehicle,
        case_field="additional.vehicle_value",
        portal_field_intent="Vehicle estimated value",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    # --- Declarations / additional details ---
    FieldMappingDefinition(
        mapping_id="fu.declarations.years_without_claim",
        section=MappingSection.declarations,
        case_field="additional.years_without_claim",
        portal_field_intent="No. of Years Without Claim",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Operator/verified only — never invent from documents.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.declarations.accident_history",
        section=MappingSection.declarations,
        case_field="additional.accident_history",
        portal_field_intent="Accident / claims declaration answers",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.declarations.claims_history",
        section=MappingSection.declarations,
        case_field="additional.claims_history",
        portal_field_intent="Prior claims history declaration",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
    ),
    # --- Coverage / plan (explicit only) ---
    FieldMappingDefinition(
        mapping_id="fu.coverage.selection",
        section=MappingSection.coverage,
        case_field="additional.coverage_preference",
        portal_field_intent="Plan Details — Motor Third Party Liability (MVP default)",
        verification=MappingVerification.verified,
        required_for_live=True,
        typically_manual=False,
        notes=(
            "MVP auto-selects Motor Third Party Liability via pane-scoped label "
            "#divWizard-p-1. Configurable plan_key; never selects Comprehensive "
            "when key=tpl."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.documents.supporting",
        section=MappingSection.declarations,
        case_field=None,
        portal_field_intent="Supporting document attachments when required by portal",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
    ),
    # --- Output capture (after Submit Quotation → Summary → Print) ---
    FieldMappingDefinition(
        mapping_id="fu.output.quotation",
        section=MappingSection.coverage,
        case_field=None,
        portal_field_intent=(
            "Capture quotation/reference number, premium, summary, and Motor Quotation PDF"
        ),
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "Output-only after Submit Quotation. Outcomes: quotation_submitted, "
            "referred, payment_required, policy_issued — never fabricate; never treat "
            "Submit Quotation as policy bind or payment."
        ),
    ),
)


def _shared_mapping(mapping_id: str) -> FieldMappingDefinition:
    return next(m for m in FIDELITY_FIELD_MAPPINGS if m.mapping_id == mapping_id)


# Buy -> VCC mapping intents (from the client recording). portal_field_intent is NOT
# a selector. Custom Card Date is the VCC *Declaration Date*, never the header date.
FIDELITY_VCC_FIELD_MAPPINGS: tuple[FieldMappingDefinition, ...] = (
    FieldMappingDefinition(
        mapping_id="fu.vcc.product_line",
        section=MappingSection.initial_quotation,
        case_field=None,
        portal_field_intent=(
            "Motor -> New Quotation -> Buy Insurance for a New or Used Car -> "
            "Individual -> VCC"
        ),
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Heyaza and Used are out of scope.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.custom_card_number",
        section=MappingSection.initial_quotation,
        case_field="vcc.vcc_card_number",
        portal_field_intent="Custom Card Number (VCC Card No.)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Card No. only - never the Declaration No. or chassis.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.custom_card_date",
        section=MappingSection.initial_quotation,
        case_field="vcc.vcc_declaration_date",
        portal_field_intent="Custom Card Date (VCC Declaration Date)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Uses the Declaration Date, NOT the certificate header date.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.customs_center",
        section=MappingSection.initial_quotation,
        case_field="vcc.vcc_customs_center",
        portal_field_intent="Custom Card Center (customs center dropdown)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.date_of_birth",
        section=MappingSection.customer,
        case_field="customer.date_of_birth",
        portal_field_intent="Date Of Birth (initial form)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Source: Emirates ID.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.emirates_to_register",
        section=MappingSection.vehicle,
        case_field="additional.registration_region",
        portal_field_intent="Emirates To Register (operator-selected dropdown)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Chosen by the operator in Additional Information - never inferred.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.emirates_id",
        section=MappingSection.customer,
        case_field="customer.emirates_id_number",
        portal_field_intent="Emirates ID (initial form)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.dubai_tcf",
        section=MappingSection.vehicle,
        case_field="driving_licence.licence_traffic_code",
        portal_field_intent="Dubai TCF No (only when Emirates To Register = Dubai)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "Verified Driving Licence Traffic Code. Required only for Dubai "
            "(checked separately)."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.assured_name",
        section=MappingSection.customer,
        case_field="customer.name_en",
        portal_field_intent="Assured Name (insured person from Emirates ID)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="VCC 'Importer or Owner' is never used as the Assured Name.",
    ),
    _shared_mapping("fu.customer.nationality"),
    _shared_mapping("fu.customer.gender"),
    _shared_mapping("fu.customer.phone"),
    _shared_mapping("fu.customer.email"),
    FieldMappingDefinition(
        mapping_id="fu.vcc.chassis_number",
        section=MappingSection.vehicle,
        case_field="vehicle.chassis_number",
        portal_field_intent="Chassis Number on Basic Information (from the VCC)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="Autofills make/model/year; valid returned details are preserved.",
    ),
    _shared_mapping("fu.vehicle.make"),
    _shared_mapping("fu.vehicle.model"),
    _shared_mapping("fu.vehicle.year"),
    _shared_mapping("fu.declarations.years_without_claim"),
    FieldMappingDefinition(
        mapping_id="fu.vcc.first_registration_date",
        section=MappingSection.vehicle,
        case_field="additional.first_registration_date",
        portal_field_intent="Date of First Registration (Basic Information)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Operator-entered; the portal then calculates Vehicle Age.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.licence_issue_date",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_issue_date",
        portal_field_intent="License Issue Date (Basic Information)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="From the Driving Licence; the portal then calculates Driving Exp.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.licence_place_of_issue",
        section=MappingSection.driving_licence,
        case_field="driving_licence.licence_place_of_issue",
        portal_field_intent="License Place of Issue (Basic Information)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        notes="From the Driving Licence; must be one of the emirates.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.agency_type",
        section=MappingSection.vehicle,
        case_field="additional.agency_repair",
        portal_field_intent="Agency Type (Yes/No)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        typically_manual=True,
        notes=(
            "Set by the portal from the first registration date (observed live). "
            "Optional operator override, used only if the portal leaves it empty."
        ),
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.valid_insurance",
        section=MappingSection.declarations,
        case_field="additional.has_valid_insurance",
        portal_field_intent="Do you have a valid insurance policy currently? (Yes/No)",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
        notes="Mandatory on the portal (blocks Next). Operator-selected.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.previous_policy_type",
        section=MappingSection.declarations,
        case_field="additional.previous_policy_type",
        portal_field_intent="Previous Policy Type",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=True,
        typically_manual=True,
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.coverage",
        section=MappingSection.coverage,
        case_field=None,
        portal_field_intent=(
            "Plan Details - Motor Comprehensive Non-High Value (automatic for VCC)"
        ),
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes="Renewal stays on TPL.",
    ),
    FieldMappingDefinition(
        mapping_id="fu.vcc.output",
        section=MappingSection.coverage,
        case_field=None,
        portal_field_intent="Capture quotation reference/premium/PDF, or the referral",
        verification=MappingVerification.requires_portal_verification,
        required_for_live=False,
        notes=(
            "VCC is expected to be a referral: premium is masked and a referral is "
            "never submitted automatically. Never fabricate values."
        ),
    ),
)


class FidelityUnitedAdapter(InsurerAdapter):
    insurer_id = InsurerId.fidelity_united
    display_name = "Fidelity United"

    adapter_configured = True
    # Full quotation submit remains unimplemented. Basic Info test uses a
    # dedicated endpoint and does not flip this dry-run readiness flag.
    browser_automation_implemented = False

    @property
    def portal_url(self) -> str | None:
        return load_fidelity_portal_settings().portal_url

    def field_mapping_definitions(self) -> list[FieldMappingDefinition]:
        return list(FIDELITY_FIELD_MAPPINGS)

    def workflow_stages(self) -> list[str]:
        plan = build_fidelity_navigation_plan()
        return plan.stage_ids or list(FIDELITY_WORKFLOW_STAGES)

    def _validate_vcc(
        self,
        *,
        job_id: str,
        payload: ReviewPayload,
        review_confirmed: bool,
    ) -> DryRunValidationResult:
        logger.info(
            "Fidelity United VCC dry-run validation job_id=%s review_confirmed=%s",
            job_id,
            review_confirmed,
        )
        extra_blockers: list[str] = list(
            vcc_live_blockers(get_settings().fidelity_vcc_live_verified)
        )
        extra_warnings: list[str] = list(self.browser_foundation().readiness_notes())

        region = payload.additional.registration_region
        if region and not normalize_emirate_option(region):
            extra_blockers.append(
                "Emirates To Register must be one of the portal's emirates "
                "(Abu Dhabi, Dubai, Sharjah, Ajman, Umm Al Quwain, Ras Al Khaimah, "
                "Fujairah)."
            )
        if normalize_emirate_option(region) == "Dubai" and not resolve_case_field(
            payload, "driving_licence.licence_traffic_code"
        ):
            extra_blockers.append(
                "Dubai TCF No is required for Dubai: the Driving Licence Traffic "
                "Code is missing."
            )
        if not payload.vcc.vcc_declaration_date:
            extra_warnings.append(
                "Declaration Date is empty; the certificate header date is never "
                "used as Custom Card Date."
            )

        assessed = [
            self.assess_mapping(definition, payload)
            for definition in FIDELITY_VCC_FIELD_MAPPINGS
        ]
        result = self.build_dry_run_result(
            job_id=job_id,
            payload=payload,
            review_confirmed=review_confirmed,
            assessed=assessed,
            extra_blockers=extra_blockers,
            extra_warnings=extra_warnings,
        )
        result.workflow_stages = list(FIDELITY_VCC_WORKFLOW_STAGES)
        return result

    def browser_foundation(self) -> FidelityBrowserFoundation:
        return FidelityBrowserFoundation()

    def validate_pre_submission(
        self,
        *,
        job_id: str,
        payload: ReviewPayload,
        review_confirmed: bool,
        insurance_type: str | None = None,
    ) -> DryRunValidationResult:
        if str(getattr(insurance_type, "value", insurance_type) or "") == "buy_vcc":
            return self._validate_vcc(
                job_id=job_id,
                payload=payload,
                review_confirmed=review_confirmed,
            )
        logger.info(
            "Fidelity United dry-run validation job_id=%s review_confirmed=%s",
            job_id,
            review_confirmed,
        )
        extra_warnings: list[str] = []
        foundation = self.browser_foundation()
        extra_warnings.extend(foundation.readiness_notes())

        owner = resolve_case_field(payload, "vehicle.vehicle_owner")
        customer_name = resolve_case_field(payload, "customer.name_en")
        if not owner and customer_name:
            extra_warnings.append(
                "Assured name is falling back to customer.name_en because "
                "vehicle.vehicle_owner (Mulkiya Owner) is empty — verify before live use."
            )
        assured_def = next(
            m for m in FIDELITY_FIELD_MAPPINGS if m.mapping_id == "fu.customer.assured_name"
        )
        _value, source = resolve_mapping_value(payload, assured_def)
        if source == "customer.name_en" and owner is None:
            # Already warned above; keep single clear message
            pass

        plate_raw = resolve_case_field(payload, "vehicle.plate_raw")
        plate_code = resolve_case_field(payload, "vehicle.plate_code")
        plate_number = resolve_case_field(payload, "vehicle.plate_number")
        if plate_raw and (not plate_code or not plate_number):
            extra_warnings.append(
                "Combined plate_raw is present but plate_code and/or plate_number "
                "are incomplete — confirm Fidelity separate plate fields before live use."
            )

        return self.build_dry_run_result(
            job_id=job_id,
            payload=payload,
            review_confirmed=review_confirmed,
            extra_warnings=extra_warnings,
        )

    def execute_quotation(self, *, job_id: str, payload: ReviewPayload) -> QuotationResult:
        raise NotImplementedError(
            "Fidelity full quotation submit/print is disabled. Use the Basic "
            f"Information test endpoint only (job_id={job_id})."
        )
