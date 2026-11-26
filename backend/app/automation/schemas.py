"""Shared automation data models (Phase 4A — dry-run / mapping only)."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class InsurerId(str, Enum):
    fidelity_united = "fidelity_united"
    sukoon = "sukoon"


class AutomationStatus(str, Enum):
    """Lifecycle of insurer automation for a job (Phase 4A uses dry-run states only)."""

    not_started = "not_started"
    dry_run_complete = "dry_run_complete"
    blocked = "blocked"
    awaiting_portal_verification = "awaiting_portal_verification"
    ready = "ready"
    running = "running"
    needs_action = "needs_action"
    quoted = "quoted"
    # Live-capture outcomes (Phase 4B+) — distinct from policy bind / payment
    quotation_submitted = "quotation_submitted"
    referred = "referred"
    payment_required = "payment_required"
    policy_issued = "policy_issued"
    failed = "failed"


class QuotationOutcome(str, Enum):
    """
    Result of a portal quotation attempt — not equivalent to policy issuance.

    Capture-only until live automation is implemented.
    """

    quotation_submitted = "quotation_submitted"
    referred = "referred"
    payment_required = "payment_required"
    policy_issued = "policy_issued"


class MappingSection(str, Enum):
    initial_quotation = "initial_quotation"
    customer = "customer"
    driving_licence = "driving_licence"
    vehicle = "vehicle"
    declarations = "declarations"
    coverage = "coverage"


class MappingVerification(str, Enum):
    """Whether the portal control / option has been verified against the live portal."""

    verified = "verified"
    requires_portal_verification = "requires_portal_verification"
    not_applicable = "not_applicable"


class FieldAvailability(str, Enum):
    available = "available"
    missing = "missing"
    manual_input_required = "manual_input_required"
    unverified_mapping = "unverified_mapping"
    not_mapped = "not_mapped"


class QuotationResult(BaseModel):
    """
    Normalized quotation response from a live automation run.

    Phase 4A never fabricates values — dry-run leaves this null.
    Submit Quotation ≠ policy issuance ≠ payment ≠ referral.
    """

    insurer: InsurerId
    quotation_number: str | None = None
    premium: str | None = None
    currency: str | None = None
    status: str | None = None
    outcome: QuotationOutcome | None = None
    pdf_path: str | None = None
    summary_captured: bool = False
    error: str | None = None
    human_action_required: str | None = None
    captured_at: datetime | None = None


class FieldMappingDefinition(BaseModel):
    """Static mapping intent from confirmed case → insurer portal (no selectors)."""

    mapping_id: str
    section: MappingSection
    # Path into ReviewPayload / additional (e.g. "customer.name_en"); None = portal-only slot
    case_field: str | None = None
    # Optional alternate paths tried only when case_field is empty (insurer-specific).
    fallback_case_fields: list[str] = Field(default_factory=list)
    # Human-readable intent for the portal slot — NOT a CSS/XPath selector
    portal_field_intent: str
    verification: MappingVerification = MappingVerification.requires_portal_verification
    # True when live automation cannot proceed until this portal slot is verified
    required_for_live: bool = True
    # True when the case value is expected from operator entry, not documents
    typically_manual: bool = False
    notes: str | None = None


class MappedFieldStatus(BaseModel):
    """Per-field dry-run assessment (no raw PII)."""

    mapping_id: str
    section: MappingSection
    case_field: str | None = None
    portal_field_intent: str
    verification: MappingVerification
    availability: FieldAvailability
    value_present: bool = False
    required_for_live: bool = True
    typically_manual: bool = False
    notes: str | None = None


class DryRunValidationResult(BaseModel):
    insurer: InsurerId
    insurer_display_name: str
    portal_url: str | None = None
    job_id: str
    review_confirmed: bool
    adapter_configured: bool
    browser_automation_implemented: bool = False
    ready_for_live_automation: bool = False
    automation_status: AutomationStatus
    fields_available: list[MappedFieldStatus] = Field(default_factory=list)
    missing_required: list[MappedFieldStatus] = Field(default_factory=list)
    manual_input_required: list[MappedFieldStatus] = Field(default_factory=list)
    unverified_portal_mappings: list[MappedFieldStatus] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Ordered portal workflow intents (no selectors) when the adapter defines them
    workflow_stages: list[str] = Field(default_factory=list)
    # Always null in Phase 4A dry-run
    quotation: QuotationResult | None = None


class AutomationDryRunRequest(BaseModel):
    insurer: InsurerId = InsurerId.fidelity_united


class AutomationDryRunResponse(BaseModel):
    validation: DryRunValidationResult
    # Explicit guarantee for clients/tests: dry-run never returns a live quote
    quotation: QuotationResult | None = None
    playwright_launched: Literal[False] = False


class FidelityBasicInfoTestRequest(BaseModel):
    """
    Operator-authorized Basic Information portal test.

    acknowledge_live_draft must be true — Proceed to Quote may create a live draft.
    Quotation submit / print / payment remain disabled.
    """

    acknowledge_live_draft: bool = False


class FieldActionResultOut(BaseModel):
    field_id: str
    status: str
    detail: str | None = None


class FidelityBasicInfoTestResponse(BaseModel):
    job_id: str
    success: bool
    stopped_at: str
    playwright_launched: bool
    session_reused: bool = False
    session_saved: bool = False
    mulem_error_seen: bool = False
    mulem_dismissed: bool = False
    proceeded_to_quote: bool = False
    basic_info_reached: bool = False
    next_clicked: bool = False
    submit_clicked: Literal[False] = False
    print_clicked: Literal[False] = False
    payment_clicked: Literal[False] = False
    field_results: list[FieldActionResultOut] = Field(default_factory=list)
    chassis_autofill_observed: dict[str, bool] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    portal_url: str | None = None
    warning_banner: str = (
        "Proceed to Quote may create a live draft on the Fidelity portal. "
        "This run fills Basic Information and clicks Next once. "
        "It never submits, prints, or pays."
    )


class FidelityPlanDetailsRequest(BaseModel):
    """
    Operator-authorized Plan Details automation (MVP: TPL default).

    acknowledge_live_draft must be true. Never submits, prints, or pays.
    resume_from_plan_details continues from an authenticated Plan Details session
    after Basic Information human intervention (e.g. Vehicle Modified).
    """

    acknowledge_live_draft: bool = False
    resume_from_plan_details: bool = False
    # Optional override; default comes from settings / case coverage_preference / tpl
    plan_key: str | None = None


class FidelityGenerateQuotationRequest(BaseModel):
    """
    Customer-facing Generate Quotation.

    acknowledge_live_draft: required for any live portal run.
    acknowledge_submit_quotation: required to click Submit Quotation / print PDF.
    Without submit approval the run stops after Additional Details → Previous.
    """

    acknowledge_live_draft: bool = False
    acknowledge_submit_quotation: bool = False
    resume: bool = False
    plan_key: str | None = None


class FidelityGenerateQuotationResponse(BaseModel):
    job_id: str
    success: bool
    stopped_at: str
    # Buy → VCC additions (defaults keep the Renewal response unchanged).
    insurance_type: str = "renewal"
    outcome: str | None = None  # "quotation" | "referred" | "unknown" (VCC only)
    referral_reasons: list[str] = Field(default_factory=list)
    stage: str = "start"
    progress: list[str] = Field(default_factory=list)
    playwright_launched: bool = False
    plan_label: str = "Motor Third Party Liability"
    plan_selected: bool = False
    net_to_pay: str | None = None
    quotation_reference: str | None = None
    quotation_status: str | None = None
    summary_captured: bool = False
    submit_clicked: bool = False
    print_clicked: bool = False
    payment_clicked: Literal[False] = False
    awaiting_submit_approval: bool = False
    pdf_relative_path: str | None = None
    pdf_available: bool = False
    human_action_required: str | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    portal_url: str | None = None
    warning_banner: str = (
        "Generate Quotation runs once end-to-end on the live Fidelity portal "
        "(TPL → Submit → Print). Never pays or issues a policy."
    )


class FidelityPlanDetailsResponse(BaseModel):
    job_id: str
    success: bool
    stopped_at: str
    playwright_launched: bool
    session_reused: bool = False
    session_saved: bool = False
    resumed_from_plan_details: bool = False
    plan_key: str = "tpl"
    plan_label: str = "Motor Third Party Liability"
    plan_selected: bool = False
    comprehensive_selected: Literal[False] = False
    next_clicked: bool = False
    plan_details_reached: bool = False
    additional_details_reached: bool = False
    premium_summary: dict = Field(default_factory=dict)
    net_to_pay: str | None = None
    quotation_reference: str | None = None
    human_action_required: str | None = None
    field_results: list[FieldActionResultOut] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    portal_url: str | None = None
    submit_clicked: Literal[False] = False
    print_clicked: Literal[False] = False
    payment_clicked: Literal[False] = False
    warning_banner: str = (
        "Plan Details may update a live Fidelity draft. MVP selects Motor Third "
        "Party Liability only, captures Additional Details premium / Net to Pay, "
        "then stops. It never submits, prints, or pays."
    )
