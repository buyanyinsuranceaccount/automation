"""
Buy Insurance for a New or Used Car → VCC: portal selectors.

VERIFIED LIVE (read-only discovery, 2026-11-22, no Proceed pressed):
  * Entry:  tile ``#p-unreg``; rails ``#opt-ind`` / ``#opt-corp`` and ``.rail-option``
    (text VCC / HEYAZA / USED). After the Buy tile is clicked the portal ALREADY
    defaults to Individual + VCC. The rails are SWITCHES: clicking an already-active
    one flips it (clicking Individual while active selects Corporate). Click only
    when not active, then verify the correct form is visible.
  * The page holds several hidden form variants at once (Corporate, Heyaza, Used).
    Only the ``UnregIndVcc_*`` controls below belong to Individual → VCC.
  * Customs Center options (10, including the blank): see CUSTOMS_CENTER_OPTIONS.

FROM THE SHARED BASIC INFORMATION WIZARD (ids confirmed on a previous live Renewal
draft of the same page; enabled/disabled state for Buy confirmed by the live test):
  ``VehRegnDt``, ``DriverLicIssDt``, ``ddllicplaceofissue``, ``PrevInsValidYn``,
  ``VehPrevInsType``, ``VehModifiedYn`` (see selectors.py for the rest).
"""

from __future__ import annotations

# Flip to True only after the full live run (Basic Info → Summary) has passed.
VCC_PORTAL_SELECTORS_VERIFIED = False

# --- Entry (verified live) ---
BUY_TILE = "#p-unreg"
INDIVIDUAL_TOGGLE = "#opt-ind"
CORPORATE_TOGGLE = "#opt-corp"
RAIL_OPTION = ".rail-option"
VCC_TOGGLE_TEXT_RE = r"^\s*VCC\s*$"

# --- Individual → VCC initial form (verified live) ---
CUSTOM_CARD_NUMBER = "#UnregIndVcc_CustomCardNumber"
CUSTOM_CARD_DATE = "#UnregIndVcc_CustomCardDate"  # Declaration Date, dd/mm/yyyy
CUSTOM_CARD_CENTER = "#UnregIndVcc_CustomCardCenter"  # select2
DATE_OF_BIRTH = "#UnregIndVcc_AssuredDob"
EMIRATES_TO_REGISTER = "#UnregIndVcc_EmiratesToRegister"  # select2
EMIRATES_ID = "#UnregIndVcc_EmiratesId"
DUBAI_TCF = "#UnregIndVcc_DubaiTCF"  # appears only when Emirates To Register = Dubai
PROCEED_BUTTON = "button.submit-btn"  # visible one (several variants exist)
# The Corporate-VCC variant — must stay hidden when Individual is selected.
CORPORATE_VCC_FORM_PROBE = "#UnRegCorpVcc_CustomCardNumber"

# Customs centers offered by the portal (verified live).
CUSTOMS_CENTER_OPTIONS: tuple[str, ...] = (
    "Abu Dhabi Customs",
    "Ajman Customs",
    "Al Ain Customs",
    "Dubai Customs",
    "Fujairah Customs",
    "Ghuwaifat Customs",
    "Ras Al Khaimah Customs",
    "Sharjah Customs",
    "Umm Al Quwain Customs",
)

# Issuing-office email domains printed on VCC cards -> the option above. Only
# domains confirmed from a real card are listed; unknown domains map to nothing.
CUSTOMS_CENTER_EMAIL_DOMAINS: dict[str, str] = {
    "uaqport.ae": "Umm Al Quwain Customs",
}

# Arabic emirate names on VCC issuer headers -> the option above. Used only for
# the issuing customs office ("جمارك <emirate>"), never for other location text.
CUSTOMS_CENTER_ARABIC_NAMES: dict[str, str] = {
    "دبي": "Dubai Customs",
    "أبوظبي": "Abu Dhabi Customs",
    "ابوظبي": "Abu Dhabi Customs",
    "أبو ظبي": "Abu Dhabi Customs",
    "عجمان": "Ajman Customs",
    "العين": "Al Ain Customs",
    "الفجيرة": "Fujairah Customs",
    "الغويفات": "Ghuwaifat Customs",
    "رأس الخيمة": "Ras Al Khaimah Customs",
    "الشارقة": "Sharjah Customs",
    "أم القيوين": "Umm Al Quwain Customs",
}

# --- Basic Information extras (shared wizard) ---
FIRST_REGISTRATION_DATE = "#VehRegnDt"
LICENCE_ISSUE_DATE = "#DriverLicIssDt"
LICENCE_PLACE_OF_ISSUE = "#ddllicplaceofissue"
VALID_INSURANCE_YES = 'input[name="Policy.PolPrevInsValidYn"][value="Y"]'
VALID_INSURANCE_NO = 'input[name="Policy.PolPrevInsValidYn"][value="N"]'
# Set BY THE PORTAL when the first registration date is entered (observed live:
# Brand New -> No, Agency Type -> Yes for a 2026 first registration). Read-only for us.
BRAND_NEW_RADIOS = 'input[name="Vehicle.VehBrandNewYn"]'
AGENCY_TYPE_RADIOS = 'input[name="Vehicle.VehAgencyRep1Yn"]'
AGENCY_TYPE_YES = 'input[name="Vehicle.VehAgencyRep1Yn"][value="Y"]'
AGENCY_TYPE_NO = 'input[name="Vehicle.VehAgencyRep1Yn"][value="N"]'
# Derived by the portal from the dates above (it requires them before Next):
BASIC_AGE = "#PolAssrAge"  # from Date Of Birth
VEHICLE_AGE = "#VehAge"  # from Date of First Registration
DRIVING_EXPERIENCE = "#ddldrvexperience"  # from Licence Issue Date
PREVIOUS_POLICY_TYPE = "#VehPrevInsType"  # options: Motor Comprehensive / Motor Third Party Liability

# --- Summary page (after Additional Details → Next) ---
# The portal spells it "Referal Conditions"; match both spellings.
REFERRAL_TEXT_RE = r"Refer+al\s+Conditions|referral\s+criteria|\bis\s+a\s+referral\b"
SUMMARY_HEADING_RE = r"Your\s+Submission\s+Details\s+Are\s+As\s+Below"

# Summary controls (verified live from an operator walkthrough). NEVER clicked:
#   ReferrlBtn      "Submit For Review/Referral"
#   btnRefOptSubmit "Submit" inside the Referral Request dialog (RefOptRemarks / RefOptDefaultRemarks)
# Harmless (never needed): btnReferCancel, btnSummEdit, btnDocUpload,
# btnSummGotoList, btnSummGotoDash.
FORBIDDEN_VCC_CONTROL_IDS = (
    "ReferrlBtn",
    "btnRefOptSubmit",
    "ManualReferrlBtn",
    "BtnPayOnline",
)

# Controls the VCC flow must NEVER click (referral submission, payment, issuance).
FORBIDDEN_VCC_CONTROL_RES = (
    r"submit\s*for\s*review",
    r"referr?al",
    r"proceed\s*to\s*pay",
    r"send\s*payment\s*link",
    r"issue\s*policy",
    r"\bbind\b",
)

# Ordered stage intents (no selectors) for dry-run reporting.
FIDELITY_VCC_WORKFLOW_STAGES: tuple[str, ...] = (
    "login",
    "motor",
    "new_quotation",
    "buy_insurance_new_or_used_car",
    "individual",
    "vcc",
    "initial_form",
    "basic_information",
    "plan_details",
    "submit_quotation",
    "summary",
    "quotation_or_referral",
)
