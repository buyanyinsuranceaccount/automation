"""Insurance-type (workflow) rules shared by OCR, review, API, and automation.

Two workflows share one Upload → OCR → Review → Additional Information →
Generate Quotation pipeline:

* ``renewal`` — Renew My Own Vehicle Insurance (existing; unchanged).
* ``buy_vcc`` — Buy Insurance for a New or Used Car → VCC.

Heyaza, Used-specific and Name Change workflows are intentionally out of scope.
"""

from __future__ import annotations

from app.models import DocumentCategory, InsuranceType

INSURANCE_TYPE_LABELS: dict[InsuranceType, str] = {
    InsuranceType.renewal: "Renew My Own Vehicle Insurance",
    InsuranceType.buy_vcc: "Buy Insurance for a New or Used Car (VCC)",
}

# Quotation prerequisites per workflow. Renewal has no hard document gate today
# (preserved). VCC requires Emirates ID, Driving Licence and VCC; Mulkiya is NOT
# required (a new vehicle has no registration card yet).
REQUIRED_DOCUMENT_CATEGORIES: dict[InsuranceType, tuple[DocumentCategory, ...]] = {
    InsuranceType.renewal: (),
    InsuranceType.buy_vcc: (
        DocumentCategory.emirates_id,
        DocumentCategory.driving_licence,
        DocumentCategory.vcc,
    ),
}

# Upload categories offered per workflow (VCC never offered on Renewal jobs).
ALLOWED_UPLOAD_CATEGORIES: dict[InsuranceType, frozenset[DocumentCategory]] = {
    InsuranceType.renewal: frozenset(
        {
            DocumentCategory.emirates_id,
            DocumentCategory.driving_licence,
            DocumentCategory.mulkiya,
            DocumentCategory.mulkiya_front,
            DocumentCategory.mulkiya_back,
            DocumentCategory.other,
        }
    ),
    InsuranceType.buy_vcc: frozenset(
        {
            DocumentCategory.emirates_id,
            DocumentCategory.driving_licence,
            DocumentCategory.vcc,
            # Tolerated but never required for VCC.
            DocumentCategory.mulkiya,
            DocumentCategory.mulkiya_front,
            DocumentCategory.mulkiya_back,
            DocumentCategory.other,
        }
    ),
}

# Fidelity "Emirates To Register" options observed in the client recording
# (Buy → VCC initial form dropdown). The operator picks one explicitly; the
# system never infers it from documents.
EMIRATES_TO_REGISTER_OPTIONS: tuple[str, ...] = (
    "Abu Dhabi",
    "Dubai",
    "Sharjah",
    "Ajman",
    "Umm Al Quwain",
    "Ras Al Khaimah",
    "Fujairah",
)

# Plan used automatically for VCC (client requirement). Renewal stays on TPL.
VCC_DEFAULT_PLAN_KEY = "comprehensive_nhv"


def coerce_insurance_type(value: InsuranceType | str | None) -> InsuranceType:
    if isinstance(value, InsuranceType):
        return value
    if not value:
        return InsuranceType.renewal
    try:
        return InsuranceType(str(value))
    except ValueError:
        return InsuranceType.renewal


def normalize_emirate_option(value: str | None) -> str | None:
    """Return the canonical option label for a known emirate, else None."""
    if not value:
        return None
    key = " ".join(value.split()).strip().casefold()
    for option in EMIRATES_TO_REGISTER_OPTIONS:
        if option.casefold() == key:
            return option
    return None


def required_document_categories(
    insurance_type: InsuranceType | str | None,
) -> tuple[DocumentCategory, ...]:
    return REQUIRED_DOCUMENT_CATEGORIES[coerce_insurance_type(insurance_type)]


def missing_document_categories(
    insurance_type: InsuranceType | str | None,
    uploaded: set[DocumentCategory] | frozenset[DocumentCategory],
) -> list[DocumentCategory]:
    """Required upload categories not yet present (informational; mixed images allowed)."""
    return [
        cat
        for cat in required_document_categories(insurance_type)
        if cat not in uploaded
    ]


def normalize_customs_center(value: str | None) -> str | None:
    """Map OCR/operator text to a portal Custom Card Center option, else None.

    Accepts "Dubai Customs", "dubai customs", "Dubai" ... Never guesses: text that
    matches none of the portal's observed options returns None (treated as missing).
    """
    from app.automation.fidelity.vcc_selectors import CUSTOMS_CENTER_OPTIONS  # noqa: PLC0415

    if not value:
        return None
    key = " ".join(value.split()).strip().casefold()
    if not key:
        return None
    for option in CUSTOMS_CENTER_OPTIONS:
        full = option.casefold()
        if key == full or key + " customs" == full or key == full.removesuffix(" customs"):
            return option
    return None
