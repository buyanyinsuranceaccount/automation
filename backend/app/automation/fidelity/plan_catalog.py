"""
Configurable Fidelity Plan Details catalog.

MVP default is Motor Third Party Liability (TPL) per client confirmation.
Other plans can be added later without changing the selection engine.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FidelityPlanOption:
    """One selectable plan on Plan Details."""

    key: str
    label: str
    # Labels that must never be clicked when this plan is requested
    exclude_labels: tuple[str, ...] = ()
    # Alternate visible texts observed on the portal
    label_aliases: tuple[str, ...] = ()


# Keys are stable API/config identifiers; labels are portal-visible text
# confirmed in portal dumps / client MVP scope.
FIDELITY_PLAN_CATALOG: dict[str, FidelityPlanOption] = {
    "tpl": FidelityPlanOption(
        key="tpl",
        label="Motor Third Party Liability",
        # Never match Comprehensive card or its "Third Party Liability (property damage)" cover
        exclude_labels=(
            "Motor Comprehensive",
            "Non-High Value",
            "Vehicle Own Damage",
        ),
        # Exact product title only — do NOT alias bare "Third Party Liability"
        # (that text appears as a cover inside Comprehensive).
        label_aliases=("TPL",),
    ),
    "comprehensive": FidelityPlanOption(
        key="comprehensive",
        label="Motor Comprehensive",
        exclude_labels=("Motor Third Party Liability",),
        label_aliases=("Comprehensive",),
    ),
}

# Buy → VCC plan (client recording): the portal offers "Motor Comprehensive
# Non-High Value" and "Motor Third Party Liability". VCC selects the former
# automatically; Renewal keeps TPL. Kept separate from "comprehensive" so the
# Renewal catalog behaviour is unchanged.
FIDELITY_PLAN_CATALOG["comprehensive_nhv"] = FidelityPlanOption(
    key="comprehensive_nhv",
    label="Motor Comprehensive Non-High Value",
    exclude_labels=("Motor Third Party Liability",),
    label_aliases=("Comprehensive Non-High Value",),
)

DEFAULT_FIDELITY_PLAN_KEY = "tpl"


def resolve_plan_option(plan_key: str | None) -> FidelityPlanOption:
    key = (plan_key or DEFAULT_FIDELITY_PLAN_KEY).strip().lower() or DEFAULT_FIDELITY_PLAN_KEY
    if key not in FIDELITY_PLAN_CATALOG:
        raise ValueError(
            f"Unknown Fidelity plan key {key!r}; "
            f"known={sorted(FIDELITY_PLAN_CATALOG)}"
        )
    return FIDELITY_PLAN_CATALOG[key]


def plan_key_from_coverage_preference(preference: str | None) -> str:
    """Map case coverage_preference text to a catalog key; default TPL."""
    text = (preference or "").strip().lower()
    if not text:
        return DEFAULT_FIDELITY_PLAN_KEY
    if "comprehensive" in text and "third" not in text and "tpl" not in text:
        return "comprehensive"
    if "third" in text or "tpl" in text or "liability" in text:
        return "tpl"
    # Client MVP: unknown strings still default to TPL
    return DEFAULT_FIDELITY_PLAN_KEY
