"""
Fidelity workflow navigation plan — stage intents + accessible-name candidates.

Candidates come from the confirmed client recording labels (Motor, Renew, …).
They are NOT verified CSS/XPath selectors and must not be auto-clicked against
the live portal until Phase 4B verification marks them verified=True.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StageDiscoveryHint:
    stage_id: str
    intent: str
    # Accessible-name / role-name candidates from confirmed workflow text
    name_candidates: tuple[str, ...] = ()
    verified: bool = False


@dataclass(frozen=True)
class FidelityNavigationPlan:
    stages: tuple[StageDiscoveryHint, ...]
    notes: str = (
        "Navigation plan is discovery-only. Do not invent selectors or click "
        "unverified stages against the live portal."
    )

    @property
    def stage_ids(self) -> list[str]:
        return [s.stage_id for s in self.stages]

    def unverified_stages(self) -> list[StageDiscoveryHint]:
        return [s for s in self.stages if not s.verified]


def build_fidelity_navigation_plan() -> FidelityNavigationPlan:
    """Build the ordered Fidelity Motor quotation stage plan."""
    stages = (
        StageDiscoveryHint(
            stage_id="login",
            intent="Authenticate to Fidelity United portal",
            name_candidates=("Login", "Sign in", "Username", "Password"),
        ),
        StageDiscoveryHint(
            stage_id="motor",
            intent="Open Motor product area",
            name_candidates=("Motor",),
        ),
        StageDiscoveryHint(
            stage_id="new_quotation",
            intent="Start New Quotation",
            name_candidates=("New Quotation", "New Quote"),
        ),
        StageDiscoveryHint(
            stage_id="renew",
            intent="Select Renew path (confirmed individual motor workflow)",
            name_candidates=("Renew",),
        ),
        StageDiscoveryHint(
            stage_id="individual",
            intent="Select Individual policyholder",
            name_candidates=("Individual",),
        ),
        StageDiscoveryHint(
            stage_id="initial_form",
            intent="Complete initial quotation details form",
            name_candidates=(),
        ),
        StageDiscoveryHint(
            stage_id="basic_information",
            intent="Fill Basic Information",
            name_candidates=("Basic Information", "Basic Info"),
        ),
        StageDiscoveryHint(
            stage_id="plan_details",
            intent="Select Plan Details / coverage explicitly",
            name_candidates=("Plan Details", "Plan"),
        ),
        StageDiscoveryHint(
            stage_id="additional_details",
            intent="Fill Additional Details (incl. years without claim)",
            name_candidates=("Additional Details", "Additional Detail"),
        ),
        StageDiscoveryHint(
            stage_id="submit_quotation",
            intent="Submit Quotation (not policy bind / payment)",
            name_candidates=("Submit Quotation", "Submit"),
        ),
        StageDiscoveryHint(
            stage_id="summary",
            intent="Capture quotation summary",
            name_candidates=("Summary",),
        ),
        StageDiscoveryHint(
            stage_id="print_documents",
            intent="Open Print Documents",
            name_candidates=("Print Documents", "Print"),
        ),
        StageDiscoveryHint(
            stage_id="motor_quotation_pdf",
            intent="Download Motor Quotation PDF",
            name_candidates=("Motor Quotation", "PDF", "Download"),
        ),
    )
    return FidelityNavigationPlan(stages=stages)


@dataclass
class StageProbeResult:
    stage_id: str
    matched_name: str | None
    found: bool
    verified: bool


async def probe_stage_presence(page, hint: StageDiscoveryHint) -> StageProbeResult:
    """
    Probe whether any accessible-name candidate for a stage is visible.

    Read-only: never clicks. Safe to use on a mocked page in tests.
    """
    for name in hint.name_candidates:
        for role in ("button", "link", "tab", "menuitem"):
            locator = page.get_by_role(role, name=name, exact=False)
            try:
                count = await locator.count()
            except Exception:  # noqa: BLE001
                continue
            if count < 1:
                continue
            try:
                if await locator.first.is_visible():
                    return StageProbeResult(
                        stage_id=hint.stage_id,
                        matched_name=name,
                        found=True,
                        verified=hint.verified,
                    )
            except Exception:  # noqa: BLE001
                continue
        # Fallback: label text
        locator = page.get_by_text(name, exact=False)
        try:
            count = await locator.count()
            if count > 0 and await locator.first.is_visible():
                return StageProbeResult(
                    stage_id=hint.stage_id,
                    matched_name=name,
                    found=True,
                    verified=hint.verified,
                )
        except Exception:  # noqa: BLE001
            continue
    return StageProbeResult(
        stage_id=hint.stage_id,
        matched_name=None,
        found=False,
        verified=hint.verified,
    )
