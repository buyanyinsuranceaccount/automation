"""
Verified Fidelity United Playwright selectors (exploration-confirmed).

Only selectors exercised against the live portal in Phase 4B discovery.
Do not add invented CSS/XPath here.
"""

from __future__ import annotations

# --- Login (verified) ---
LOGIN_LINK_RE = r"sign\s*in"
LOGIN_USER_ID = "#txtLoginId"
LOGIN_PASSWORD_ID = "#txtPasswd"
LOGIN_SUBMIT_RE = r"sign\s*in"

# --- Step 1: Renew entry (verified) ---
MOTOR_MENU_RE = r"^\s*Motor\s*$"
NEW_QUOTATION_RE = r"new\s*quotation"
RENEW_TILE_TEXT_RE = r"^RENEW MY OWN VEHICLE INSURANCE$"
INDIVIDUAL_ID = "#opt-ind"
PLACE_OF_REG_STEP1 = "#RegInd_PlaceOfRegistration"
PLATE_CODE_STEP1 = "#RegInd_PlateCode"
PLATE_NUMBER_STEP1 = "#RegInd_PlateNumber"
DOB_STEP1 = "#RegInd_AssuredDob"
EMIRATES_ID_STEP1 = "#RegInd_EmiratesId"
DUBAI_TCF_STEP1 = "#RegInd_DubaiTcf"
PROCEED_BUTTON = "button.submit-btn"

# --- Step 2: Basic Information (verified) ---
MOBILE = "#PolAssrMob"
EMAIL = "#PolAssrMail"
# Zero-size duplicates sharing the same name= (jQuery Validate reads these too)
MOBILE_NAME_DUP = "#EmailPolAssrMobile"
EMAIL_NAME_DUP = "#EmailPolAssrEmail"
NATIONALITY = "#PolAssrNation"
ASSURED_NAME = "#assrnameinput"
GENDER_RADIOS = "#PolAssrSex"
DOB_BASIC = "#PolAssrDob"
CHASSIS = "#VehicleChassisNo"
YEARS_WITHOUT_CLAIM = "#VehicleNcd"
PLACE_OF_REG_BASIC = "#VehRegnLoc"
REGION_GCC = "#VehicleRegion"  # separate from place of registration — do not confuse
TCF_BASIC_READONLY = "#PolAssrTcfNo"

# Vehicle autofill observation targets (do not invent fills)
VEHICLE_MAKE = "#VehicleMake"
VEHICLE_MODEL = "#VehicleModel"
VEHICLE_YEAR = "#VehicleModelYear"
# Basic Information — Vehicle Modified radios (live dump plan_details_pane_dump_89a9a044):
#   name=Vehicle.VehModifiedYn value=Y|N  (duplicate id VehModifiedYn)
# Operator selects Yes/No; automation only detects the choice then clicks Next.
VEHICLE_MODIFIED_NAME = "Vehicle.VehModifiedYn"
VEHICLE_MODIFIED_NO_CSS = 'input[name="Vehicle.VehModifiedYn"][value="N"]'
VEHICLE_MODIFIED_YES_CSS = 'input[name="Vehicle.VehModifiedYn"][value="Y"]'

# Wizard (verified against portal dumps) — never click Submit / Print / Pay
WIZARD_NEXT_RE = r"^next$"
WIZARD_PREVIOUS_RE = r"^previous$"
# Live-evidenced in plan_details_deep_inspect_89a9a044.json actions[]:
#   <a href="#next">Next</a> and <a href="#previous">Previous</a>
WIZARD_NEXT_HREF = 'a[href="#next"]'
WIZARD_PREVIOUS_HREF = 'a[href="#previous"]'
WIZARD_BASIC_PANE = "#divWizard-p-0"
WIZARD_PLAN_DETAILS_PANE = "#divWizard-p-1"
WIZARD_ADDITIONAL_DETAILS_PANE = "#divWizard-p-2"
WIZARD_SUMMARY_PANE = "#divWizard-p-3"  # shell id verified; content after Submit unverified
WIZARD_PLAN_TAB = "#divWizard-t-1"
WIZARD_ADDITIONAL_TAB = "#divWizard-t-2"
WIZARD_SUMMARY_TAB = "#divWizard-t-3"

# Submit Quotation — live-verified on Plan Details (Quote Information sidebar):
#   <a id="submitquotbtn" class="btn btn-primary" href="#">Submit Quotation</a>
# Client flow: click here after TPL select — do not go Additional Details → Previous.
SUBMIT_QUOTATION_ID = "#submitquotbtn"
SUBMIT_QUOTATION_RE = r"^\s*submit\s+quotation\s*$"
SUBMIT_QUOTATION_LABEL_VERIFIED = True
SUBMIT_QUOTATION_ELEMENT_VERIFIED = True

# Print Documents — verified on an existing quotation Summary/view page
# (fidelity_readonly_report2.json existing_quote_view):
#   <a class="btn btn-crystal-clear text-white w-100 p-0 mb-2">Print Documents</a>
#   nested <span class="btn-LeftIcon">Print Documents</span>
# Never confuse with Proceed To Pay (#BtnPayOnline) / Send Payment Link / Referral.
#
# Client Print Documents dialog — live-verified
# (data/quotations/b9b1a6ce.../print_documents_inspect.json):
#   #chkSelectAllDocument  (selects all docs incl. Motor Quotation; empty label)
#   #chkTerms1 / #chkTerms2 / #chkTerms  (terms must be accepted)
#   then Print Section
# Older client wording "Document + Motor Quotation" maps to Select All Document.
PRINT_DOCUMENTS_RE = r"^\s*print\s+documents\s*$"
PRINT_DOCUMENTS_VERIFIED = True
PRINT_DOCUMENTS_CSS_HINT = "a.btn.btn-crystal-clear"
PRINT_SELECT_ALL_DOCUMENT_ID = "chkSelectAllDocument"
PRINT_TERMS_IDS = ("chkTerms", "chkTerms1", "chkTerms2")
PRINT_DOC_LABEL_RES = (
    r"motor\s*quotation",
    r"^\s*documents?\s*$",
    r"quotation\s*(schedule|summary|form|document)",
    r"agree.*terms\s+and\s+conditions",
    r"i\s+agree\s+to\s+all\s+terms",
)
PRINT_DOC_LABELS_VERIFIED = True
# Prefer exact "Print Section"; bare "Print" is a fallback only.
PRINT_POPUP_BUTTON_RE = r"^\s*print(\s+section)?\s*$"
PRINT_SECTION_BUTTON_RE = r"^\s*print\s+section\s*$"
PRINT_POPUP_BUTTON_VERIFIED = True

# Forbidden post-submit actions (observed on Summary view — never click)
FORBIDDEN_SUMMARY_CONTROL_IDS = (
    "BtnPayOnline",
    "ManualReferrlBtn",
)
FORBIDDEN_SUMMARY_CONTROL_RES = (
    r"proceed\s*to\s*pay",
    r"send\s*payment\s*link",
    r"submit\s*for\s*review",
    r"referral\s*manual",
    r"issue\s*policy",
    r"\bbind\b",
)

# Plan Details — live-verified product cards (premium_submit_inspect_a971cb8b.json):
#   TPL Select Plan: a.select_btn.det_click.det_click_1010
#     label includes "Motor Third Party Liability Select Plan 1000.0 AED + VAT"
#   Comprehensive card: #divProduct_1001 with class containing active1 when selected
# Never treat cover text "Third Party Liability (property damage)" inside Comprehensive
# as the TPL product card.
PLAN_SECTION_TITLE_RE = r"Choose\s+Your\s+Plan"
PLAN_TPL_LABEL = "Motor Third Party Liability"
PLAN_COMPREHENSIVE_LABEL = "Motor Comprehensive"
PLAN_PRODUCT_CARD_CSS = "[id^=divProduct_], .divProduct"
PLAN_TPL_SELECT_BTN_CSS = "a.select_btn.det_click_1010"
PLAN_SELECT_BTN_RE = r"^\s*select\s*plan\s*$"

# Premium display — live-verified on Plan Details Choose Your Plan cards
# (premium_submit_inspect_a971cb8b.json): "1000.0 AED + VAT" on
# Motor Third Party Liability / "2593.8 AED + VAT" on Comprehensive.
# Literal "Net to Pay" label was NOT present; we capture the displayed plan
# premium amount (AED + VAT) for the selected plan label.
PREMIUM_SUMMARY_RE = r"premium|net\s*to\s*pay|total\s*premium|amount\s*payable|quotation|aed\s*\+\s*vat"
NET_TO_PAY_RE = r"net\s*to\s*pay"
PLAN_PREMIUM_AED_VAT_RE = r"([0-9]+(?:\.[0-9]+)?)\s*AED\s*\+\s*VAT"
QUOTE_REFERENCE_LABEL_RE = r"Your\s*Quote\s*/\s*Reference\s*Number\s*:"
QUOTE_REFERENCE_VALUE_RE = r"\bQ/\d{1,3}/\d{1,4}/\d{1,3}/\d{4,}\b"
NET_TO_PAY_VERIFIED = True  # via displayed plan premium (AED + VAT), not a Net-to-Pay label
PLAN_PRODUCT_CARD_VERIFIED = True  # divProduct_* / Select Plan cards observed live

# Mulem / portal error modal (expected SweetAlert v1 or v2)
MULEM_OK_RE = r"^ok$"
MULEM_ERROR_SNIPPET = "mulem"
# Classic SweetAlert v1 (Fidelity "Error !" / Mulem dialog)
SWEET_ALERT_V1 = ".sweet-alert"
SWEET_ALERT_V1_CONFIRM = ".sweet-alert button.confirm, .sweet-alert .confirm"
SWAL2_CONFIRM = ".swal2-confirm, button.swal2-confirm"

# Human-intervention Basic Info field (rare) — never auto-answer
VEHICLE_MODIFIED_MANDATORY_RE = r"vehicle\s+modified\s+is\s+mandatory"
