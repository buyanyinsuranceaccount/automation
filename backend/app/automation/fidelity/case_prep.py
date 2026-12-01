"""
Prepare confirmed case values for Fidelity Basic Information test runs.

Uses ReviewPayload only — never invents missing OCR data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.automation.base import resolve_case_field
from app.review_schema import ReviewPayload
from app.services.extract import suggest_plate_split

# Step-1 place-of-registration option texts used on renew form (verified: DUBAI works).
_PLACE_STEP1_ALIASES: dict[str, str] = {
    "dubai": "DUBAI",
    "دبي": "DUBAI",
    "abu dhabi": "ABU DHABI",
    "abudhabi": "ABU DHABI",
    "أبوظبي": "ABU DHABI",
    "ابوظبي": "ABU DHABI",
    "sharjah": "SHARJAH",
    "الشارقة": "SHARJAH",
    "ajman": "AJMAN",
    "عجمان": "AJMAN",
    "umm al quwain": "UMM AL QUWAIN",
    "ام القيوين": "UMM AL QUWAIN",
    "ras al khaimah": "RAS AL KHAIMAH",
    "رأس الخيمة": "RAS AL KHAIMAH",
    "راس الخيمة": "RAS AL KHAIMAH",
    "fujairah": "FUJAIRAH",
    "الفجيرة": "FUJAIRAH",
}

# Step-2 VehRegnLoc option texts (verified).
_PLACE_BASIC_ALIASES: dict[str, str] = {
    "dubai": "Dubai",
    "دبي": "Dubai",
    "abu dhabi": "Abu Dhabi",
    "abudhabi": "Abu Dhabi",
    "أبوظبي": "Abu Dhabi",
    "ابوظبي": "Abu Dhabi",
    "sharjah": "Sharjah",
    "الشارقة": "Sharjah",
    "ajman": "Ajman",
    "عجمان": "Ajman",
    "umm al quwain": "Umm Al Quwain",
    "ام القيوين": "Umm Al Quwain",
    "ras al khaimah": "Ras Al Khaimah",
    "رأس الخيمة": "Ras Al Khaimah",
    "راس الخيمة": "Ras Al Khaimah",
    "fujairah": "Fujairah",
    "الفجيرة": "Fujairah",
}


def _norm(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(str(value).split()).strip()
    return cleaned or None


def normalize_portal_dob(raw: str | None) -> str | None:
    """Convert YYYY-MM-DD or similar to DD/MM/YYYY when unambiguous."""
    value = _norm(raw)
    if not value:
        return None
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
        return value
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if m:
        return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
    m = re.fullmatch(r"(\d{2})-(\d{2})-(\d{4})", value)
    if m:
        return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"
    return value


def normalize_emirates_id(raw: str | None) -> str | None:
    """
    Normalize Emirates ID to 784-XXXX-XXXXXXX-X when 15 digits are present.

    Does not invent digits — returns cleaned original when length is unexpected.
    """
    value = _norm(raw)
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) == 15 and digits.startswith("784"):
        return f"{digits[:3]}-{digits[3:7]}-{digits[7:14]}-{digits[14]}"
    return value


def emirates_id_digits(raw: str | None) -> str | None:
    value = _norm(raw)
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return digits or None


def emirates_id_mask_payload(digits: str) -> str:
    """
    Digits to type into Fidelity's masked Emirates ID field.

    The control already displays a fixed 784- prefix. Typing all 15 digits
    doubles the prefix (e.g. 784-7841-...). Always return the trailing 12.
    """
    if len(digits) == 15 and digits.startswith("784"):
        return digits[3:]
    return digits


def normalize_gender_label(raw: str | None) -> str | None:
    value = _norm(raw)
    if not value:
        return None
    key = value.casefold()
    if key in {"m", "male", "man"}:
        return "Male"
    if key in {"f", "female", "woman"}:
        return "Female"
    return None


def normalize_place_step1(raw: str | None) -> str | None:
    value = _norm(raw)
    if not value:
        return None
    return _PLACE_STEP1_ALIASES.get(value.casefold(), value.upper())


def normalize_place_basic(raw: str | None) -> str | None:
    value = _norm(raw)
    if not value:
        return None
    return _PLACE_BASIC_ALIASES.get(value.casefold(), value.title())


def is_dubai_place(raw: str | None) -> bool:
    value = _norm(raw)
    if not value:
        return False
    key = value.casefold()
    if "dubai" in key or "دبي" in key:
        return True
    return _PLACE_STEP1_ALIASES.get(key) == "DUBAI"


def normalize_ncd_option(raw: str | None) -> str | None:
    """Map years_without_claim to verified VehicleNcd option text."""
    value = _norm(raw)
    if not value:
        return None
    m = re.search(r"(\d+)", value)
    if not m:
        return None
    years = int(m.group(1))
    if years == 1:
        return "1 Year"
    return f"{years} Years" if years != 0 else "0 Year"


def resolve_plate_parts(payload: ReviewPayload) -> tuple[str | None, str | None]:
    code = resolve_case_field(payload, "vehicle.plate_code")
    number = resolve_case_field(payload, "vehicle.plate_number")
    if code and number:
        # If number still looks combined, prefer split
        if "/" in number or "-" in number:
            split_code, split_number = suggest_plate_split(number)
            if split_code and split_number:
                return split_code, split_number
        return code, number
    plate_raw = resolve_case_field(payload, "vehicle.plate_raw")
    if plate_raw:
        split_code, split_number = suggest_plate_split(plate_raw)
        if split_code and split_number:
            return split_code, split_number
    if number and not code:
        split_code, split_number = suggest_plate_split(number)
        if split_code and split_number:
            return split_code, split_number
    return code, number


@dataclass
class FidelityBasicInfoCaseValues:
    """In-process case values for the Basic Info test (never returned as PII)."""

    place_of_registration: str | None
    place_step1: str | None
    place_basic: str | None
    plate_code: str | None
    plate_number: str | None
    date_of_birth: str | None
    emirates_id: str | None
    dubai_tcf: str | None
    needs_dubai_tcf: bool
    mobile: str | None
    email: str | None
    nationality: str | None
    assured_name: str | None
    gender_label: str | None
    chassis: str | None
    years_without_claim_option: str | None
    # Optional OCR fallbacks — used only if portal autofill leaves Make/Model empty
    vehicle_make: str | None = None
    vehicle_model: str | None = None
    manufacturing_year: str | None = None
    # Explicit operator Yes/No only ('Y' | 'N'); None -> the human-intervention path.
    vehicle_modified_choice: str | None = None
    missing_required: list[str] = field(default_factory=list)


def prepare_basic_info_case_values(payload: ReviewPayload) -> FidelityBasicInfoCaseValues:
    place = resolve_case_field(
        payload, "additional.registration_region"
    ) or resolve_case_field(payload, "vehicle.registration_place")
    plate_code, plate_number = resolve_plate_parts(payload)
    dob = normalize_portal_dob(resolve_case_field(payload, "customer.date_of_birth"))
    eid = normalize_emirates_id(
        resolve_case_field(payload, "customer.emirates_id_number")
    )
    tcf = resolve_case_field(payload, "vehicle.traffic_file_number")
    if not tcf:
        tcf = resolve_case_field(payload, "driving_licence.licence_traffic_code")
    needs_tcf = is_dubai_place(place)

    owner = resolve_case_field(payload, "vehicle.vehicle_owner")
    assured = owner or resolve_case_field(payload, "customer.name_en")
    gender = normalize_gender_label(resolve_case_field(payload, "additional.gender"))
    ncd = normalize_ncd_option(
        resolve_case_field(payload, "additional.years_without_claim")
    )

    values = FidelityBasicInfoCaseValues(
        place_of_registration=place,
        place_step1=normalize_place_step1(place),
        place_basic=normalize_place_basic(place),
        plate_code=plate_code,
        plate_number=plate_number,
        date_of_birth=dob,
        emirates_id=eid,
        dubai_tcf=tcf,
        needs_dubai_tcf=needs_tcf,
        mobile=resolve_case_field(payload, "additional.phone"),
        email=resolve_case_field(payload, "additional.email"),
        nationality=resolve_case_field(payload, "customer.nationality"),
        assured_name=assured,
        gender_label=gender,
        chassis=resolve_case_field(payload, "vehicle.chassis_number"),
        years_without_claim_option=ncd,
        vehicle_make=resolve_case_field(payload, "vehicle.vehicle_make"),
        vehicle_model=resolve_case_field(payload, "vehicle.vehicle_model"),
        manufacturing_year=resolve_case_field(payload, "vehicle.manufacturing_year"),
        vehicle_modified_choice=normalize_yes_no_choice(
            payload.additional.vehicle_modifications
        ),
    )

    required_checks: list[tuple[str, str | None]] = [
        ("place_of_registration", values.place_step1),
        ("plate_code", values.plate_code),
        ("plate_number", values.plate_number),
        ("date_of_birth", values.date_of_birth),
        ("emirates_id_number", values.emirates_id),
        ("mobile", values.mobile),
        ("email", values.email),
        ("nationality", values.nationality),
        ("assured_name", values.assured_name),
        ("gender", values.gender_label),
        ("chassis_number", values.chassis),
        ("years_without_claim", values.years_without_claim_option),
        # Applied by the automation; the portal is never left waiting for a person.
        ("vehicle_modified", values.vehicle_modified_choice),
    ]
    if needs_tcf:
        required_checks.append(("dubai_tcf", values.dubai_tcf))

    values.missing_required = [name for name, val in required_checks if not val]
    return values


# ---------------------------------------------------------------------------
# Buy Insurance for a New or Used Car → VCC
# ---------------------------------------------------------------------------

_PORTAL_DATE_RE = re.compile(r"\d{2}/\d{2}/\d{4}")

# Previous Policy Type options offered by the portal (verified on the shared page).
_PREVIOUS_POLICY_TYPES: dict[str, str] = {
    "motor comprehensive": "Motor Comprehensive",
    "comprehensive": "Motor Comprehensive",
    "motor third party liability": "Motor Third Party Liability",
    "third party liability": "Motor Third Party Liability",
    "tpl": "Motor Third Party Liability",
}


def normalize_previous_policy_type(raw: str | None) -> str | None:
    value = _norm(raw)
    if not value:
        return None
    return _PREVIOUS_POLICY_TYPES.get(value.casefold())


def normalize_yes_no_choice(raw: str | None) -> str | None:
    """Return 'Y' / 'N' only for an explicit yes/no operator value, else None.

    Never guesses: 'none', blank, free text, etc. all return None so the existing
    human-intervention path asks the operator instead of choosing for them.
    """
    value = _norm(raw)
    if not value:
        return None
    key = value.casefold()
    if key in {"y", "yes", "true"}:
        return "Y"
    if key in {"n", "no", "false"}:
        return "N"
    return None


@dataclass
class FidelityVccCaseValues(FidelityBasicInfoCaseValues):
    """Case values for the Buy → VCC workflow.

    Extends the Basic Information values (reused as-is after Proceed) with the
    VCC initial-form fields. ``custom_card_date`` is the VCC *Declaration Date*,
    never the certificate header date.
    """

    custom_card_number: str | None = None
    custom_card_date: str | None = None  # DD/MM/YYYY from the Declaration Date
    customs_center: str | None = None  # canonical portal option
    emirates_to_register: str | None = None  # canonical dropdown option
    # Basic Information (Buy): entered by the operator / read from the licence.
    first_registration_date: str | None = None  # DD/MM/YYYY
    licence_issue_date: str | None = None  # DD/MM/YYYY (Driving Licence)
    licence_place_of_issue: str | None = None  # canonical emirate (Driving Licence)
    valid_insurance_choice: str | None = None
    previous_policy_type: str | None = None  # canonical portal option
    # Optional override ('Y' | 'N'); the portal normally derives Agency Type itself.
    agency_repair_choice: str | None = None


def prepare_vcc_case_values(payload: ReviewPayload) -> FidelityVccCaseValues:
    """Build VCC case values from a confirmed review. Never invents values."""
    from app.insurance_types import normalize_emirate_option  # noqa: PLC0415

    emirate = normalize_emirate_option(payload.additional.registration_region)
    from app.insurance_types import normalize_customs_center  # noqa: PLC0415

    def _portal_date(raw: str | None) -> str | None:
        value = normalize_portal_dob(raw)
        if value and not _PORTAL_DATE_RE.fullmatch(value):
            return None  # unreadable/ambiguous → treated as missing, never guessed
        return value

    declaration_date = _portal_date(
        resolve_case_field(payload, "vcc.vcc_declaration_date")
    )
    first_registration = _portal_date(
        resolve_case_field(payload, "additional.first_registration_date")
    )
    licence_issue = _portal_date(
        resolve_case_field(payload, "driving_licence.licence_issue_date")
    )
    licence_place = normalize_emirate_option(
        resolve_case_field(payload, "driving_licence.licence_place_of_issue")
    )
    dob = normalize_portal_dob(resolve_case_field(payload, "customer.date_of_birth"))
    eid = normalize_emirates_id(
        resolve_case_field(payload, "customer.emirates_id_number")
    )
    # Dubai TCF: the verified Driving Licence Traffic Code only (never the Mulkiya
    # vehicle T.C., which a VCC job does not have).
    tcf = resolve_case_field(payload, "driving_licence.licence_traffic_code")
    needs_tcf = emirate == "Dubai"

    # Insured person from the Emirates ID. A VCC "Importer or Owner" is a company
    # and must never become the Assured Name.
    assured = resolve_case_field(payload, "customer.name_en")
    gender = normalize_gender_label(resolve_case_field(payload, "additional.gender"))
    ncd = normalize_ncd_option(
        resolve_case_field(payload, "additional.years_without_claim")
    )

    values = FidelityVccCaseValues(
        place_of_registration=emirate,
        place_step1=emirate,
        place_basic=normalize_place_basic(emirate),
        plate_code=None,
        plate_number=None,
        date_of_birth=dob,
        emirates_id=eid,
        dubai_tcf=tcf,
        needs_dubai_tcf=needs_tcf,
        mobile=resolve_case_field(payload, "additional.phone"),
        email=resolve_case_field(payload, "additional.email"),
        nationality=resolve_case_field(payload, "customer.nationality"),
        assured_name=assured,
        gender_label=gender,
        chassis=resolve_case_field(payload, "vehicle.chassis_number"),
        years_without_claim_option=ncd,
        # OCR fallbacks only if portal autofill leaves them empty — never required.
        vehicle_make=resolve_case_field(payload, "vehicle.vehicle_make"),
        vehicle_model=resolve_case_field(payload, "vehicle.vehicle_model"),
        manufacturing_year=resolve_case_field(payload, "vehicle.manufacturing_year"),
        custom_card_number=resolve_case_field(payload, "vcc.vcc_card_number"),
        custom_card_date=declaration_date,
        customs_center=normalize_customs_center(
            resolve_case_field(payload, "vcc.vcc_customs_center")
        ),
        emirates_to_register=emirate,
        first_registration_date=first_registration,
        licence_issue_date=licence_issue,
        licence_place_of_issue=licence_place,
        vehicle_modified_choice=normalize_yes_no_choice(
            payload.additional.vehicle_modifications
        ),
        valid_insurance_choice=normalize_yes_no_choice(
            payload.additional.has_valid_insurance
        ),
        previous_policy_type=normalize_previous_policy_type(
            payload.additional.previous_policy_type
        ),
        agency_repair_choice=normalize_yes_no_choice(payload.additional.agency_repair),
    )

    required_checks: list[tuple[str, str | None]] = [
        ("custom_card_number", values.custom_card_number),
        ("declaration_date", values.custom_card_date),
        ("customs_center", values.customs_center),
        ("emirates_to_register", values.emirates_to_register),
        ("date_of_birth", values.date_of_birth),
        ("emirates_id_number", values.emirates_id),
        ("mobile", values.mobile),
        ("email", values.email),
        ("nationality", values.nationality),
        ("assured_name", values.assured_name),
        ("gender", values.gender_label),
        ("chassis_number", values.chassis),
        ("years_without_claim", values.years_without_claim_option),
        # Applied by the automation; the portal is never left waiting for a person.
        ("vehicle_modified", values.vehicle_modified_choice),
        # Mandatory (red) on the portal's Basic Information page.
        ("first_registration_date", values.first_registration_date),
        ("licence_issue_date", values.licence_issue_date),
        ("licence_place_of_issue", values.licence_place_of_issue),
        # The portal blocks Next with "…valid insurance policy currently? is Mandatory".
        ("valid_insurance", values.valid_insurance_choice),
        ("previous_policy_type", values.previous_policy_type),
    ]
    # Agency Type and Brand New are NOT asked for: the portal sets both itself from
    # the Date of First Registration (observed live). agency_repair stays an optional
    # override used only if the portal leaves Agency Type empty.
    if needs_tcf:
        required_checks.append(("dubai_tcf", values.dubai_tcf))
    # Make / Model / Year are deliberately NOT required: OCR or Fidelity autofill
    # after the chassis supplies them.
    values.missing_required = [name for name, val in required_checks if not val]
    return values
