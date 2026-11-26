"""Shared insurer adapter interface (minimal — not a plugin framework)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.automation.schemas import (
    AutomationStatus,
    DryRunValidationResult,
    FieldAvailability,
    FieldMappingDefinition,
    InsurerId,
    MappedFieldStatus,
    MappingVerification,
    QuotationResult,
)
from app.review_schema import ReviewPayload


class InsurerAdapter(ABC):
    """
    Contract for Fidelity United / Sukoon adapters.

    Phase 4A: field mapping + dry-run validation only.
    Live Playwright execution is deferred to Phase 4B+.
    """

    insurer_id: InsurerId
    display_name: str
    portal_url: str | None

    adapter_configured: bool = False
    browser_automation_implemented: bool = False

    @abstractmethod
    def field_mapping_definitions(self) -> list[FieldMappingDefinition]:
        """Return static case→portal mapping intents for this insurer."""

    @abstractmethod
    def validate_pre_submission(
        self,
        *,
        job_id: str,
        payload: ReviewPayload,
        review_confirmed: bool,
        insurance_type: str | None = None,
    ) -> DryRunValidationResult:
        """
        Assess readiness without launching a browser or calling the portal.

        ``insurance_type`` is "renewal" (default / None) or "buy_vcc".

        Must not fabricate quotation results.
        """

    def map_fields(self, payload: ReviewPayload) -> dict[str, Any]:
        """
        Build a case-field → value dict for fields that have values.

        Values stay in-process for automation; API responses must not echo PII.
        """
        mapped: dict[str, Any] = {}
        for definition in self.field_mapping_definitions():
            if not definition.case_field and not definition.fallback_case_fields:
                continue
            value, _source = resolve_mapping_value(payload, definition)
            if value is not None:
                mapped[definition.mapping_id] = value
        return mapped

    def execute_quotation(self, *, job_id: str, payload: ReviewPayload) -> QuotationResult:
        """
        Live browser automation entry point.

        Phase 4A: not implemented — adapters must raise NotImplementedError
        rather than inventing selectors or fake quotes.
        """
        raise NotImplementedError(
            f"Live automation for {self.insurer_id.value} is not implemented in Phase 4A"
        )

    def assess_mapping(
        self,
        definition: FieldMappingDefinition,
        payload: ReviewPayload,
    ) -> MappedFieldStatus:
        value, source_path = resolve_mapping_value(payload, definition)
        value_present = value is not None
        notes = definition.notes
        if (
            value_present
            and source_path
            and definition.case_field
            and source_path != definition.case_field
        ):
            fallback_note = (
                f"Using fallback {source_path} because {definition.case_field} is empty."
            )
            notes = f"{notes} {fallback_note}".strip() if notes else fallback_note

        if definition.case_field is None and not definition.fallback_case_fields:
            availability = FieldAvailability.unverified_mapping
        elif not value_present and definition.typically_manual:
            availability = FieldAvailability.manual_input_required
        elif not value_present:
            availability = FieldAvailability.missing
        else:
            availability = FieldAvailability.available

        return MappedFieldStatus(
            mapping_id=definition.mapping_id,
            section=definition.section,
            case_field=definition.case_field,
            portal_field_intent=definition.portal_field_intent,
            verification=definition.verification,
            availability=availability,
            value_present=value_present,
            required_for_live=definition.required_for_live,
            typically_manual=definition.typically_manual,
            notes=notes,
        )

    def workflow_stages(self) -> list[str]:
        """Ordered portal stage intents (no selectors). Override per insurer."""
        return []

    def build_dry_run_result(
        self,
        *,
        job_id: str,
        payload: ReviewPayload,
        review_confirmed: bool,
        assessed: list[MappedFieldStatus] | None = None,
        extra_blockers: list[str] | None = None,
        extra_warnings: list[str] | None = None,
    ) -> DryRunValidationResult:
        """Shared dry-run assembly — never fabricates quotation results."""
        if assessed is None:
            assessed = [
                self.assess_mapping(definition, payload)
                for definition in self.field_mapping_definitions()
            ]

        fields_available = [
            m for m in assessed if m.availability == FieldAvailability.available
        ]
        missing_required = [
            m
            for m in assessed
            if m.required_for_live
            and m.case_field is not None
            and not m.value_present
        ]
        manual_input_required = [
            m
            for m in assessed
            if m.typically_manual and m.required_for_live and not m.value_present
        ]
        unverified = [
            m
            for m in assessed
            if m.verification == MappingVerification.requires_portal_verification
            and m.required_for_live
        ]

        blockers: list[str] = list(extra_blockers or [])
        warnings: list[str] = list(extra_warnings or [])

        if not review_confirmed:
            blockers.append("Review is not confirmed. Confirm the case before automation.")

        if missing_required:
            blockers.append(
                f"{len(missing_required)} required case field(s) missing for "
                f"{self.display_name} mapping."
            )

        if unverified:
            blockers.append(
                f"{len(unverified)} required portal mapping(s) still require verification "
                "before live automation."
            )

        if not self.browser_automation_implemented:
            blockers.append(
                "Live Playwright fill/submit is not implemented "
                "(browser foundation may exist; portal selectors unverified)."
            )

        optional_missing = [
            m.mapping_id
            for m in assessed
            if not m.required_for_live
            and m.case_field is not None
            and not m.value_present
        ]
        if optional_missing:
            warnings.append(
                f"{len(optional_missing)} optional mapped field(s) have no case value."
            )

        # Never mark ready while mandatory portal fields/mappings are unknown/unverified
        # or browser automation is unimplemented.
        ready = False

        if not review_confirmed:
            status = AutomationStatus.blocked
        elif unverified or not self.browser_automation_implemented:
            status = AutomationStatus.awaiting_portal_verification
        elif missing_required or blockers:
            status = AutomationStatus.blocked
        else:
            status = AutomationStatus.dry_run_complete

        return DryRunValidationResult(
            insurer=self.insurer_id,
            insurer_display_name=self.display_name,
            portal_url=self.portal_url,
            job_id=job_id,
            review_confirmed=review_confirmed,
            adapter_configured=self.adapter_configured,
            browser_automation_implemented=self.browser_automation_implemented,
            ready_for_live_automation=ready,
            automation_status=status,
            fields_available=fields_available,
            missing_required=missing_required,
            manual_input_required=manual_input_required,
            unverified_portal_mappings=unverified,
            blockers=blockers,
            warnings=warnings,
            workflow_stages=self.workflow_stages(),
            quotation=None,
        )


def resolve_case_field(payload: ReviewPayload, case_field: str) -> str | None:
    """Resolve dotted paths like 'customer.name_en' or 'additional.phone'."""
    parts = case_field.split(".", 1)
    if len(parts) != 2:
        return None
    section, name = parts
    block = getattr(payload, section, None)
    if block is None:
        return None
    raw = getattr(block, name, None)
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "true" if raw else None
    cleaned = " ".join(str(raw).split()).strip()
    return cleaned or None


def resolve_mapping_value(
    payload: ReviewPayload,
    definition: FieldMappingDefinition,
) -> tuple[str | None, str | None]:
    """
    Resolve primary case_field, then insurer-specific fallback_case_fields.

    Returns (value, source_path_used).
    """
    candidates: list[str] = []
    if definition.case_field:
        candidates.append(definition.case_field)
    candidates.extend(definition.fallback_case_fields or [])
    for path in candidates:
        value = resolve_case_field(payload, path)
        if value is not None:
            return value, path
    return None, None
