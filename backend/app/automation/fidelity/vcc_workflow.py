"""
Fidelity United — Buy Insurance for a New or Used Car → VCC workflow.

Flow (from the client recording):
  Motor → New Quotation → Buy Insurance for a New or Used Car → Individual → VCC →
  initial form (Custom Card Number, Declaration Date, Customs Center, DOB, Emirates
  ID, Emirates To Register, Dubai TCF when Dubai) → Proceed To Quote →
  Basic Information (shared wizard; chassis autofill) → Plan Details (Motor
  Comprehensive Non-High Value) → [operator approval] → Submit Quotation →
  Summary → either a quotation or a referral (never submitted).

Safety:
* Live steps are disabled unless ``fidelity_vcc_live_verified`` is true — the
  Buy/VCC selectors have not been verified against the live portal.
* A referral is NEVER submitted. "Submit For Review/Referral", payment, and policy
  issuance controls are never clicked.
* Moving past Plan Details (which creates the Fidelity quotation) requires explicit
  per-case approval (``acknowledge_submit_quotation``).
* Premium / reference / PDF are captured only when the portal actually shows them;
  a masked premium (``###.##``) is reported as not available, never invented.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession
from app.automation.fidelity import selectors as sel
from app.automation.fidelity import vcc_selectors as vsel
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _dismiss_ok_modals,
    _ensure_logged_in,
    _fill,
    _fill_and_verify,
    _fill_basic_info,
    _force_set_value,
    _handle_step1_validation_modal,
    _is_blocking_step1_validation,
    _is_duplicate_chassis_tcf_message,
    _modal_or_error_visible,
    _open_motor_new_quotation,
    _pause_then_dismiss_ok,
    _proceed_and_dismiss_mulem,
    _read_swal_message,
    _record,
    _record_duplicate_chassis_tcf_blocker,
    _select_by_label,
    _wait_basic_info_idle,
)
from app.automation.fidelity.case_prep import (
    FidelityVccCaseValues,
    emirates_id_digits,
)
from app.automation.fidelity.credentials import FidelityPortalSettings
from app.automation.fidelity.plan_catalog import resolve_plan_option
from app.automation.fidelity.plan_details_automation import (
    PlanDetailsAutomationResult,
    _capture_premium_summary,
    _record_out,
    _resolve_vehicle_modified_and_advance,
    _select_plan_in_pane,
    _strip_vehicle_modified_failures,
)
from app.automation.fidelity.plan_details_discovery import (
    PlanDetailsDiscoveryResult,
    _click_wizard_next_once,
    _plan_details_step_active,
    _wait_for_portal_idle_or_plan_details,
    is_vehicle_modified_human_gate,
)
from app.automation.fidelity.quotation_workflow import (
    QuotationWorkflowResult,
    _click_print_and_save_pdf,
    _find_submit_quotation,
    _locate_print_documents_control,
    _merge_plan_result,
    _progress,
)
from app.insurance_types import VCC_DEFAULT_PLAN_KEY

logger = logging.getLogger(__name__)

_HUMAN_WAIT_DEFAULT_MS = 180_000
VCC_DONE_MARKER = "vcc_quotation_done.json"

VCC_LIVE_UNVERIFIED_BLOCKER = (
    "Buy → VCC live automation is switched off (FIDELITY_VCC_LIVE_VERIFIED=false). "
    "Its entry, initial-form and Basic Information steps were verified on the live "
    "portal; set FIDELITY_VCC_LIVE_VERIFIED=true in backend/.env to enable it. "
    "Steps after Plan Details are not live-verified, so going past Plan Details "
    "always needs explicit per-case approval."
)


def vcc_live_blockers(live_verified: bool) -> list[str]:
    """Blockers specific to the (unverified) VCC portal steps."""
    if live_verified:
        return []
    return [VCC_LIVE_UNVERIFIED_BLOCKER]


# ---------------------------------------------------------------------------
# Pure helpers (no browser) — unit-tested offline
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")
_Q_REF = r"Q/\d{1,3}/\d{1,4}/\d{1,3}/\d{4,}"


class VccSummaryReading:
    """What the Summary page actually shows. Values are None when not shown."""

    def __init__(
        self,
        *,
        outcome: str,
        referral_reasons: list[str],
        quotation_reference: str | None,
        inquiry_reference: str | None,
        premium: str | None,
        premium_masked: bool,
        product: str | None,
    ) -> None:
        self.outcome = outcome
        self.referral_reasons = referral_reasons
        self.quotation_reference = quotation_reference
        self.inquiry_reference = inquiry_reference
        self.premium = premium
        self.premium_masked = premium_masked
        self.product = product


def parse_vcc_summary_text(text: str | None) -> VccSummaryReading:
    """
    Classify the Summary page as referral / quotation from its visible text.

    * Referral evidence is only the portal's referral banner text — never the
      presence of a "Submit For Review/Referral" button.
    * A premium is returned only when a real number follows "Net to Pay"/"Premium".
      Masked values (``AED ###.##``) yield ``premium=None, premium_masked=True``.
    """
    raw = text or ""
    flat = _WS.sub(" ", raw).strip()

    referral = bool(re.search(vsel.REFERRAL_TEXT_RE, flat, re.I))
    reasons: list[str] = []
    if referral:
        # Reasons are separate lines on the live page (e.g. "Error form Mulem Service
        # data" / "VCC is a referral" / "No existing valid insurance policy"); older
        # captures used a leading » glyph. Split on both, keeping line breaks.
        block_match = re.search(
            r"Refer+al\s+Conditions(.*?)(?:Insured\s+Information|$)",
            raw,
            re.I | re.S,
        )
        block = block_match.group(1) if block_match else raw
        block = re.sub(
            r"Your\s+policy\s+has\s+some\s+referral\s+criteria\s*;?",
            "",
            block,
            flags=re.I,
        )
        for part in re.split(r"[»•\r\n]+", block):
            cleaned = _WS.sub(" ", part).strip(" ;:-")
            if (
                cleaned
                and len(cleaned) < 200
                and not re.fullmatch(r"Refer+al\s+Conditions", cleaned, re.I)
                and cleaned not in reasons
            ):
                reasons.append(cleaned)

    quote_ref = None
    m = re.search(rf"Quotation\s*No\.?\s*:?\s*({_Q_REF})", flat, re.I) or re.search(
        rf"\b({_Q_REF})\b", flat
    )
    if m:
        quote_ref = m.group(1)
    inquiry = None
    m = re.search(r"\b(R/\d{1,3}/\d{3,})\b", flat)
    if m:
        inquiry = m.group(1)

    premium: str | None = None
    masked = False
    for label in (r"NET\s+TO\s+PAY", r"Premium"):
        for m in re.finditer(rf"{label}\s*:?\s*(?:AED\s*)?([#0-9][#0-9,\.]*)", flat, re.I):
            token = m.group(1)
            if "#" in token:
                masked = True
                continue
            if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", token):
                premium = token
                break
        if premium:
            break

    product = None
    m = re.search(
        r"Product\s*:?\s*(Motor[A-Za-z0-9\- ]+?)(?=\s+(?:Status|Sum\s+Insured|Premium)\b|$)",
        flat,
    )
    if m:
        product = m.group(1).strip()

    if referral:
        outcome = "referred"
    elif quote_ref or premium:
        outcome = "quotation"
    else:
        outcome = "unknown"
    return VccSummaryReading(
        outcome=outcome,
        referral_reasons=reasons,
        quotation_reference=quote_ref,
        inquiry_reference=inquiry,
        premium=None if masked and not premium else premium,
        premium_masked=masked and not premium,
        product=product,
    )


def is_forbidden_vcc_control(label: str | None, control_id: str | None = None) -> bool:
    """True for referral-submit / payment / issuance controls (by id or label)."""
    if control_id and control_id in vsel.FORBIDDEN_VCC_CONTROL_IDS:
        return True
    text = _WS.sub(" ", label or "").strip()
    return bool(text) and any(
        re.search(pattern, text, re.I) for pattern in vsel.FORBIDDEN_VCC_CONTROL_RES
    )


# ---------------------------------------------------------------------------
# Page-driven steps. Entry + initial form selectors are VERIFIED LIVE (see
# vcc_selectors.py). Live VCC runs are still gated by fidelity_vcc_live_verified
# until the full flow has passed an end-to-end live test.
# ---------------------------------------------------------------------------

_RAIL_ACTIVE_JS = """(css) => {
  const e = document.querySelector(css);
  return !!e && /\\bactive\\b/.test(e.className || '');
}"""

_VCC_RAIL_ACTIVE_JS = """() => {
  const n = Array.from(document.querySelectorAll('.rail-option'))
    .find(e => (e.innerText || '').trim().toUpperCase() === 'VCC');
  return !!n && /\\bactive\\b/.test(n.className || '');
}"""


async def _visible(page: Any, css: str) -> bool:
    try:
        loc = page.locator(css).first
        return bool(await loc.count()) and await loc.is_visible()
    except Exception:  # noqa: BLE001
        return False


async def _wait_until(check, *, timeout_ms: int = 4000, step_ms: int = 250) -> bool:
    waited = 0
    while waited <= timeout_ms:
        if await check():
            return True
        await asyncio_sleep_ms(step_ms)
        waited += step_ms
    return False


async def asyncio_sleep_ms(ms: int) -> None:
    import asyncio  # noqa: PLC0415

    await asyncio.sleep(ms / 1000)


async def _navigate_buy_vcc(page: Any, result: BasicInfoTestRunResult) -> None:
    """
    Motor → New Quotation → Buy Insurance… → Individual → VCC.

    The portal defaults to Individual + VCC after the Buy tile is clicked, and the
    rails are SWITCHES (clicking an active one flips it). So: click a rail only when
    it is not active, then verify the Individual-VCC form is visible and the
    Corporate-VCC variant is hidden before anything is filled.
    """
    await _open_motor_new_quotation(page)  # verified (shared with Renewal)

    tile = page.locator(vsel.BUY_TILE)
    await tile.wait_for(state="visible", timeout=15000)

    # The tile can be clicked before the page has wired up its handler, in which
    # case the Individual/VCC rails never appear. Click, wait for the rails, and
    # click again if they did not show (up to 3 tries) — no fixed sleeps.
    rails_shown = False
    for _attempt in range(3):
        already_active = bool(
            await page.evaluate(_RAIL_ACTIVE_JS, vsel.BUY_TILE)
        )  # class 'active' on the tile means the Buy form is already open
        if not already_active:
            await tile.click(timeout=8000)
        try:
            await page.locator(vsel.INDIVIDUAL_TOGGLE).wait_for(
                state="visible", timeout=4000
            )
            rails_shown = True
            break
        except Exception:  # noqa: BLE001
            continue
    if not rails_shown:
        raise RuntimeError("Individual/VCC rails did not appear after the Buy tile")
    _record(result, "nav.buy_insurance", "filled")
    await page.wait_for_timeout(250)  # let the rail's default state settle

    async def _individual_active() -> bool:
        return bool(await page.evaluate(_RAIL_ACTIVE_JS, vsel.INDIVIDUAL_TOGGLE))

    async def _vcc_active() -> bool:
        return bool(await page.evaluate(_VCC_RAIL_ACTIVE_JS))

    if not await _individual_active():
        await page.locator(vsel.INDIVIDUAL_TOGGLE).click(timeout=8000)
        if not await _wait_until(_individual_active):
            raise RuntimeError("Individual toggle did not become active")
    _record(result, "nav.individual", "filled", "ensured_active")

    if not await _vcc_active():
        await page.locator(
            vsel.RAIL_OPTION, has_text=re.compile(vsel.VCC_TOGGLE_TEXT_RE, re.I)
        ).first.click(timeout=8000)
        if not await _wait_until(_vcc_active):
            raise RuntimeError("VCC toggle did not become active")
    _record(result, "nav.vcc", "filled", "ensured_active")

    # Correct form shown, wrong variant hidden — otherwise refuse to fill anything.
    await page.locator(vsel.CUSTOM_CARD_NUMBER).wait_for(state="visible", timeout=15000)
    if await _visible(page, vsel.CORPORATE_VCC_FORM_PROBE):
        raise RuntimeError("Corporate VCC form is visible; refusing to fill")
    if bool(await page.evaluate(_RAIL_ACTIVE_JS, vsel.CORPORATE_TOGGLE)):
        raise RuntimeError("Corporate toggle is active; refusing to fill")


async def _read_digits(page: Any, css: str) -> str:
    try:
        raw = await page.locator(css).first.input_value()
    except Exception:  # noqa: BLE001
        return ""
    return re.sub(r"\D", "", raw or "")


async def _read_value(page: Any, css: str) -> str:
    try:
        return (await page.locator(css).first.input_value()) or ""
    except Exception:  # noqa: BLE001
        return ""


async def _set_date_field(
    page: Any, css: str, value: str, result: BasicInfoTestRunResult, field_id: str
) -> bool:
    """Type a DD/MM/YYYY date into a portal datepicker input and verify it stuck."""
    await _force_set_value(page, css, value)
    await _fill(page, css, value)
    await page.keyboard.press("Escape")  # close the datepicker popup if open
    if await _read_value(page, css) == value:
        _record(result, field_id, "filled")
        return True
    _record(result, field_id, "error", "value_not_retained")
    result.errors.append(f"{field_id} was not retained by the portal")
    return False


async def _type_date_like_user(page: Any, css: str, value: str) -> bool:
    """
    Enter a DD/MM/YYYY date with real keystrokes + Tab.

    The portal derives Age / Vehicle Age / Driving Experience from dates via
    handlers that value-injection (`_force_set_value`) does not trigger. Returns
    True when the input holds exactly the requested value afterwards.
    """
    loc = page.locator(css).first
    for text in (value, value.replace("/", "")):
        try:
            await loc.click(timeout=3000)
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
            await page.keyboard.type(text, delay=25)
            await page.keyboard.press("Tab")
        except Exception:  # noqa: BLE001
            continue
        await page.wait_for_timeout(250)
        if await _read_value(page, css) == value:
            return True
    return False


async def _checked_radio(page: Any, css: str) -> str | None:
    """Value of the checked radio in a group (read-only), else None."""
    try:
        return await page.evaluate(
            """(css) => { const c = document.querySelector(css + ':checked');
                          return c ? c.value : null; }""",
            css,
        )
    except Exception:  # noqa: BLE001
        return None


async def _derived_value_ready(page: Any, css: str, *, timeout_ms: int = 6000) -> bool:
    async def _has_value() -> bool:
        return bool((await _read_value(page, css)).strip())

    return await _wait_until(_has_value, timeout_ms=timeout_ms)


async def _fill_vcc_emirates_id(
    page: Any, css: str, eid: str, result: BasicInfoTestRunResult
) -> bool:
    """
    Enter the Emirates ID and verify the control holds exactly the confirmed digits.

    Masked controls differ (a fixed 784- prefix may double). Try the dashed value,
    then the trailing 12 digits, then all 15; accept only an exact digit match.
    """
    expected = emirates_id_digits(eid) or ""
    if not expected:
        return False
    loc = page.locator(css).first
    attempts = []
    if len(expected) == 15 and expected.startswith("784"):
        attempts.append(("trailing12", expected[3:]))  # works on the live control
    attempts.append(("dashed", eid))
    attempts.append(("digits15", expected))
    for name, text in attempts:
        try:
            await loc.click(timeout=3000)
            await loc.fill("", timeout=3000)
            if name == "dashed":
                await loc.fill(text, timeout=5000)
            else:
                await page.keyboard.type(text, delay=30)
            await loc.evaluate("(el) => el.blur()")
        except Exception:  # noqa: BLE001
            continue
        await page.wait_for_timeout(500)
        if await _modal_or_error_visible(page):
            await _dismiss_ok_modals(page)  # premature "Invalid Emirates ID" etc.
        if await _read_digits(page, css) == expected:
            _record(result, "vcc.step1.emirates_id", "filled", name)
            return True
    return False


async def _fill_vcc_step1(
    page: Any, values: FidelityVccCaseValues, result: BasicInfoTestRunResult
) -> None:
    """Fill the Individual-VCC initial form using the live-verified control ids."""
    assert values.custom_card_number and values.custom_card_date
    assert values.customs_center and values.emirates_to_register
    assert values.date_of_birth and values.emirates_id

    css = vsel.CUSTOM_CARD_NUMBER
    if await _fill_and_verify(page, css, values.custom_card_number):
        _record(result, "vcc.step1.custom_card_number", "filled")
    else:
        _record(result, "vcc.step1.custom_card_number", "error", "value_not_retained")
        result.errors.append("vcc.step1.custom_card_number was not retained")

    # Declaration Date (NOT the certificate header date) → Custom Card Date.
    await _set_date_field(
        page, vsel.CUSTOM_CARD_DATE, values.custom_card_date, result,
        "vcc.step1.custom_card_date",
    )

    if await _select_by_label(page, vsel.CUSTOM_CARD_CENTER, values.customs_center):
        _record(result, "vcc.step1.customs_center", "filled")
    else:
        _record(result, "vcc.step1.customs_center", "error", "option_not_found")
        result.errors.append("vcc.step1.customs_center option not found")

    await _set_date_field(
        page, vsel.DATE_OF_BIRTH, values.date_of_birth, result,
        "vcc.step1.date_of_birth",
    )

    if await _select_by_label(page, vsel.EMIRATES_TO_REGISTER, values.emirates_to_register):
        _record(result, "vcc.step1.emirates_to_register", "filled")
    else:
        _record(result, "vcc.step1.emirates_to_register", "error", "option_not_found")
        result.errors.append("vcc.step1.emirates_to_register option not found")
    if values.needs_dubai_tcf:  # Dubai reveals the TCF field: wait for it, not a fixed time

        async def _tcf_shown() -> bool:
            return await _visible(page, vsel.DUBAI_TCF)

        await _wait_until(_tcf_shown, timeout_ms=3000, step_ms=150)

    if not await _fill_vcc_emirates_id(page, vsel.EMIRATES_ID, values.emirates_id, result):
        _record(result, "vcc.step1.emirates_id", "error", "value_mismatch")
        result.errors.append(
            "vcc.step1.emirates_id did not match the confirmed value; "
            "refusing to Proceed"
        )

    if values.needs_dubai_tcf:
        if values.dubai_tcf and await _visible(page, vsel.DUBAI_TCF):
            if await _fill_and_verify(page, vsel.DUBAI_TCF, values.dubai_tcf):
                _record(result, "vcc.step1.dubai_tcf", "filled", "licence_traffic_code")
            else:
                _record(result, "vcc.step1.dubai_tcf", "error", "value_not_retained")
                result.errors.append("vcc.step1.dubai_tcf was not retained")
        else:
            _record(result, "vcc.step1.dubai_tcf", "error", "field_not_visible_or_unset")
            result.errors.append("vcc.step1.dubai_tcf could not be filled")
    else:
        _record(result, "vcc.step1.dubai_tcf", "skipped", "not_required")

    msg = await _handle_step1_validation_modal(page, result)
    if _is_blocking_step1_validation(msg):
        result.errors.append(f"Portal VCC form validation blocked: {msg}")


async def _click_vcc_proceed(page: Any, result: BasicInfoTestRunResult) -> bool:
    """Click Proceed To Quote (the visible one). Refuses while a blocking modal is open."""
    for _ in range(3):
        if not await _modal_or_error_visible(page):
            break
        msg = await _read_swal_message(page)
        await _dismiss_ok_modals(page)
        if _is_blocking_step1_validation(msg):
            result.errors.append(
                f"Refusing Proceed while validation modal is open: {msg}"
            )
            result.stopped_at = "step1_validation_blocked"
            return False
    try:
        button = page.locator(vsel.PROCEED_BUTTON).locator("visible=true").first
        await button.scroll_into_view_if_needed(timeout=5000)
        await button.click(timeout=8000)
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"Proceed To Quote click failed: {type(exc).__name__}")
        result.stopped_at = "step1_proceed_failed"
        return False
    _record(result, "vcc.step1.proceed", "filled", "clicked")
    return True


# The notice the portal raises after the chassis lookup on a NEW quote. It carries
# no decision for us, so it is dismissed the instant it appears (no pause, no wait).
_NEW_QUOTE_NOTICE_RE = re.compile(r"no\s+renewal\s+policy\s+details?\s+found", re.I)


async def _notice_watcher(
    page: Any, stop: Any, result: BasicInfoTestRunResult
) -> None:
    """
    Background task: click OK on the 'No renewal policy Details Found' warning as
    soon as it shows, so it never delays or blocks the form fill.

    Only that exact, expected notice is auto-dismissed here. Every other popup
    (validation errors, a chassis+TCF duplicate, payment prompts) is left for the
    normal handlers, which treat them as errors.
    """
    import asyncio  # noqa: PLC0415

    count = 0
    while not stop.is_set():
        try:
            if await _modal_or_error_visible(page):
                message = await _read_swal_message(page)
                if message and _NEW_QUOTE_NOTICE_RE.search(message):
                    await _dismiss_ok_modals(page)
                    count += 1
                    _record(
                        result,
                        "portal.notice.new_quote",
                        "observed",
                        f"auto_ok#{count}",
                    )
        except Exception:  # noqa: BLE001 — page may be navigating
            pass
        await asyncio.sleep(0.2)


async def _dismiss_portal_notices(
    page: Any, result: BasicInfoTestRunResult, *, source: str
) -> None:
    """
    Click OK on expected portal notices (e.g. the Mulem error after Proceed, or
    'No renewal policy Details Found. Please proceed as New Quote.' after the
    chassis lookup). A duplicate chassis + TCF notice is recorded as a hard error.
    """
    for _ in range(4):
        if not await _modal_or_error_visible(page):
            return
        message = await _read_swal_message(page)
        if _is_duplicate_chassis_tcf_message(message):
            await _record_duplicate_chassis_tcf_blocker(page, result, source=source)
            return
        _record(result, f"portal.notice.{source}", "observed", (message or "")[:140])
        await _pause_then_dismiss_ok(page, pause_ms=250)
        await page.wait_for_timeout(150)


async def _fill_vcc_basic_extras(
    page: Any, values: FidelityVccCaseValues, result: BasicInfoTestRunResult
) -> None:
    """Buy-only Basic Information fields the portal could not autofill."""
    await _dismiss_portal_notices(page, result, source="before_extras")

    # Age comes from the Date Of Birth. Re-enter it with real keystrokes when the
    # earlier injection did not make the portal calculate it.
    if values.date_of_birth and not (await _read_value(page, vsel.BASIC_AGE)).strip():
        await _type_date_like_user(page, sel.DOB_BASIC, values.date_of_birth)
    if await _derived_value_ready(page, vsel.BASIC_AGE, timeout_ms=3000):
        _record(result, "basic.age", "observed", "calculated")
    else:
        _record(result, "basic.age", "error", "not_calculated")
        result.errors.append("Age was not calculated from the Date Of Birth")

    if values.first_registration_date:
        if await _type_date_like_user(
            page, vsel.FIRST_REGISTRATION_DATE, values.first_registration_date
        ):
            _record(result, "basic.first_registration_date", "filled")
        else:
            _record(result, "basic.first_registration_date", "error", "value_not_retained")
            result.errors.append("basic.first_registration_date was not retained")
        if await _derived_value_ready(page, vsel.VEHICLE_AGE):
            _record(result, "basic.vehicle_age", "observed", "calculated")
        else:
            _record(result, "basic.vehicle_age", "error", "not_calculated")
            result.errors.append("Vehicle Age was not calculated from the first registration")
    if values.licence_issue_date:
        if await _type_date_like_user(
            page, vsel.LICENCE_ISSUE_DATE, values.licence_issue_date
        ):
            _record(result, "basic.licence_issue_date", "filled")
        else:
            _record(result, "basic.licence_issue_date", "error", "value_not_retained")
            result.errors.append("basic.licence_issue_date was not retained")
        if await _derived_value_ready(page, vsel.DRIVING_EXPERIENCE, timeout_ms=3000):
            _record(result, "basic.driving_experience", "observed", "calculated")
    if values.licence_place_of_issue:
        if await _select_by_label(
            page, vsel.LICENCE_PLACE_OF_ISSUE, values.licence_place_of_issue
        ):
            _record(result, "basic.licence_place_of_issue", "filled")
        else:
            _record(result, "basic.licence_place_of_issue", "error", "option_not_found")
            result.errors.append("basic.licence_place_of_issue option not found")

    # Brand New and Agency Type are set by the portal from the first registration
    # date. Observe them; only if the portal left Agency Type empty AND the operator
    # supplied an explicit choice is it applied (never guessed).
    brand_new = await _checked_radio(page, vsel.BRAND_NEW_RADIOS)
    _record(result, "basic.brand_new", "observed", brand_new or "unset")
    agency = await _checked_radio(page, vsel.AGENCY_TYPE_RADIOS)
    if agency:
        _record(result, "basic.agency_type", "observed", f"portal_set:{agency}")
    elif values.agency_repair_choice in ("Y", "N"):
        css = (
            vsel.AGENCY_TYPE_YES
            if values.agency_repair_choice == "Y"
            else vsel.AGENCY_TYPE_NO
        )
        try:
            await page.locator(css).first.check(timeout=5000)
            _record(result, "basic.agency_type", "filled", values.agency_repair_choice)
        except Exception as exc:  # noqa: BLE001
            _record(result, "basic.agency_type", "error", type(exc).__name__)
            result.errors.append("basic.agency_type could not be set")
    else:
        _record(result, "basic.agency_type", "error", "portal_left_unset")
        result.warnings.append(
            "Agency Type was not set by the portal and no operator choice was given; "
            "select it in Chromium."
        )

    # Only an explicit operator Yes/No is applied; otherwise the portal is left alone.
    if values.valid_insurance_choice in ("Y", "N"):
        css = (
            vsel.VALID_INSURANCE_YES
            if values.valid_insurance_choice == "Y"
            else vsel.VALID_INSURANCE_NO
        )
        try:
            await page.locator(css).first.check(timeout=5000)
            _record(result, "basic.valid_insurance", "filled", values.valid_insurance_choice)
        except Exception as exc:  # noqa: BLE001
            _record(result, "basic.valid_insurance", "error", type(exc).__name__)
            result.warnings.append("Could not set 'valid insurance policy'; set it in Chromium.")
    if values.previous_policy_type:
        if await _select_by_label(page, vsel.PREVIOUS_POLICY_TYPE, values.previous_policy_type):
            _record(result, "basic.previous_policy_type", "filled")
        else:
            _record(result, "basic.previous_policy_type", "error", "option_not_found")
            result.warnings.append("Previous Policy Type could not be set; set it in Chromium.")
    await _dismiss_portal_notices(page, result, source="after_extras")


async def _apply_explicit_vehicle_modified(
    page: Any, choice: str | None, result: PlanDetailsAutomationResult
) -> None:
    """
    Apply Vehicle Modified ONLY when the operator supplied an explicit Yes/No.

    Uses the live-verified radio selectors. With no explicit choice nothing is
    clicked — the existing human-intervention path asks the operator.
    """
    if choice not in ("Y", "N"):
        return
    css = sel.VEHICLE_MODIFIED_YES_CSS if choice == "Y" else sel.VEHICLE_MODIFIED_NO_CSS
    try:
        await page.locator(css).first.check(timeout=5000)
        _record_out(
            result,
            "basic.vehicle_modified",
            "filled",
            "operator_choice_" + ("yes" if choice == "Y" else "no"),
        )
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(
            f"Could not apply the operator's Vehicle Modified choice ({type(exc).__name__}); "
            "select it in Chromium."
        )


def _write_done_marker(pdf_dir: Path, job_id: str, reading: VccSummaryReading | None) -> None:
    try:
        pdf_dir.mkdir(parents=True, exist_ok=True)
        (pdf_dir / VCC_DONE_MARKER).write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "at": datetime.now(timezone.utc).isoformat(),
                    "outcome": reading.outcome if reading else None,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


_COMPREHENSIVE_NOT_CLICKABLE = "Could not click Select Plan for"


async def _select_vcc_plan_with_fallback(page, plan, pd):
    """
    Select the VCC plan. If Motor Comprehensive Non-High Value has no clickable
    Select Plan card for this vehicle, select Motor Third Party Liability instead
    and record a warning. Any other failure still stops the run.
    Returns (plan_used, selected).
    """
    if await _select_plan_in_pane(page, plan, pd):
        return plan, True
    not_offered = plan.key == "comprehensive_nhv" and any(
        e.startswith(_COMPREHENSIVE_NOT_CLICKABLE) for e in pd.errors
    )
    if not not_offered:
        return plan, False
    pd.errors = [e for e in pd.errors if not e.startswith(_COMPREHENSIVE_NOT_CLICKABLE)]
    fallback = resolve_plan_option("tpl")
    pd.warnings.append(
        f"{plan.label} is not offered for this vehicle on the portal; "
        f"{fallback.label} was selected instead."
    )
    pd.plan_key, pd.plan_label = fallback.key, fallback.label
    return fallback, await _select_plan_in_pane(page, fallback, pd)


async def run_vcc_quotation(
    *,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    values: FidelityVccCaseValues,
    job_id: str,
    pdf_dir: Path,
    plan_key: str | None = None,
    acknowledge_submit_quotation: bool = False,
    human_wait_ms: int = _HUMAN_WAIT_DEFAULT_MS,
) -> QuotationWorkflowResult:
    """
    Run the Buy → VCC flow once.

    Stops at Plan Details (plan selected) unless ``acknowledge_submit_quotation`` is
    true. Never submits a referral, pays, or issues a policy.
    """
    out = QuotationWorkflowResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
    )
    try:
        plan = resolve_plan_option(plan_key or VCC_DEFAULT_PLAN_KEY)
    except ValueError as exc:
        out.errors.append(str(exc))
        out.stopped_at = "invalid_plan_key"
        out.playwright_launched = False
        return out
    out.plan_key, out.plan_label = plan.key, plan.label

    if values.missing_required:
        out.errors.append(
            "Required case fields missing; refusing VCC portal run: "
            + ", ".join(values.missing_required)
        )
        out.stopped_at = "case_incomplete"
        out.playwright_launched = False
        return out

    if acknowledge_submit_quotation and (pdf_dir / VCC_DONE_MARKER).is_file():
        out.blockers.append(
            "A VCC quotation was already created for this job. "
            "Create a new job to generate another quotation."
        )
        out.stopped_at = "duplicate_submit_blocked"
        out.playwright_launched = False
        return out

    bi = BasicInfoTestRunResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
        missing_fields=list(values.missing_required),
    )
    pd = PlanDetailsAutomationResult(
        success=False,
        stopped_at="start",
        plan_key=plan.key,
        plan_label=plan.label,
        portal_url=sanitize_url(portal.portal_url),
        session_reused=bool(session.storage_state_loaded),
    )
    pd.basic_info = bi
    # One shared log so early stops still report every step that ran.
    out.field_results = bi.field_results

    watcher_stop = asyncio.Event()
    watcher_task: asyncio.Task | None = None

    try:
        _progress(out, "login")
        page = await session.new_page()
        await _ensure_logged_in(page, session, portal, bi)
        pd.session_reused = bi.session_reused or session.storage_state_loaded
        pd.session_saved = bi.session_saved

        _progress(out, "vcc_navigation")
        try:
            await _navigate_buy_vcc(page, bi)
        except Exception as exc:  # noqa: BLE001
            out.errors.append(f"Buy → VCC navigation failed: {exc}")
            out.stopped_at = "vcc_navigation_failed"
            return out

        _progress(out, "vcc_initial_form")
        await _fill_vcc_step1(page, values, bi)
        if bi.errors:
            out.errors.extend(bi.errors)
            out.stopped_at = "vcc_step1_blocked"
            return out
        if not await _click_vcc_proceed(page, bi):
            out.errors.extend(e for e in bi.errors if e not in out.errors)
            out.stopped_at = bi.stopped_at or "step1_proceed_failed"
            return out
        await _proceed_and_dismiss_mulem(
            page,
            bi,
            expected_emirates_id_digits=emirates_id_digits(values.emirates_id),
            skip_click=True,
            notice_pause_ms=250,
        )
        if not bi.basic_info_reached:
            out.errors.extend(e for e in bi.errors if e not in out.errors)
            out.warnings.extend(w for w in bi.warnings if w not in out.warnings)
            out.stopped_at = bi.stopped_at or "after_proceed"
            return out

        _progress(out, "basic_information")
        watcher_task = asyncio.create_task(_notice_watcher(page, watcher_stop, bi))
        # Shared mapping: assured name, nationality, gender, DOB, VCC chassis, years
        # without claim. Autofilled make/model/year are preserved (OCR is a fallback
        # only when autofill leaves them empty).
        await _fill_basic_info(page, values, bi)
        if bi.errors:
            out.errors.extend(bi.errors)
            out.warnings.extend(w for w in bi.warnings if w not in out.warnings)
            out.stopped_at = "basic_info_errors"
            return out
        await _fill_vcc_basic_extras(page, values, bi)
        if bi.errors:
            out.errors.extend(e for e in bi.errors if e not in out.errors)
            out.warnings.extend(w for w in bi.warnings if w not in out.warnings)
            out.stopped_at = "basic_info_errors"
            return out
        await _apply_explicit_vehicle_modified(page, values.vehicle_modified_choice, pd)

        proxy = PlanDetailsDiscoveryResult(success=False, stopped_at="basic_info_next")
        ok = await _click_wizard_next_once(page, proxy)
        pd.next_clicked = bool(proxy.next_clicked)
        for msg in proxy.warnings:
            if msg not in pd.warnings:
                pd.warnings.append(msg)
        needs_vm = (
            "vehicle_modified" in (proxy.human_gates or [])
            or any(is_vehicle_modified_human_gate(m) for m in (proxy.basic_info_blockers or []))
            or any(is_vehicle_modified_human_gate(m) for m in (proxy.errors or []))
            or any(is_vehicle_modified_human_gate(m) for m in (proxy.warnings or []))
        )
        if needs_vm and not await _plan_details_step_active(page):
            # No explicit operator Yes/No → the operator chooses in Chromium.
            if not await _resolve_vehicle_modified_and_advance(
                page,
                pd,
                choice=values.vehicle_modified_choice,
                timeout_ms=human_wait_ms
            ):
                _merge_plan_result(out, pd)
                out.stopped_at = "vehicle_modified_failed"
                return out
        else:
            for msg in proxy.errors:
                if msg not in pd.errors and not is_vehicle_modified_human_gate(msg):
                    pd.errors.append(msg)
            if not ok and not await _plan_details_step_active(page):
                pd.blockers.extend(
                    m
                    for m in proxy.basic_info_blockers
                    if not is_vehicle_modified_human_gate(m)
                )
                _merge_plan_result(out, pd)
                out.stopped_at = "next_blocked"
                return out
        if await _plan_details_step_active(page):
            pd.plan_details_reached = True
            _strip_vehicle_modified_failures(pd)
        else:
            idle = await _wait_for_portal_idle_or_plan_details(
                page, timeout_ms=15_000, require_plan_details=True
            )
            pd.plan_details_reached = bool(idle.get("advanced"))
            if not pd.plan_details_reached:
                pd.errors.append("Plan Details pane not active after Basic Info Next")
                _merge_plan_result(out, pd)
                out.stopped_at = "plan_details_not_reached"
                return out

        _progress(out, "plan_details")
        await _wait_for_portal_idle_or_plan_details(
            page, timeout_ms=10_000, require_plan_details=False
        )
        plan, selected = await _select_vcc_plan_with_fallback(page, plan, pd)
        if selected:
            out.plan_key, out.plan_label = plan.key, plan.label
        if not selected:
            _merge_plan_result(out, pd)
            out.stopped_at = "plan_select_failed"
            return out
        await page.wait_for_timeout(800)
        summary = await _capture_premium_summary(page, preferred_plan_label=plan.label)
        if summary.get("net_to_pay"):
            pd.net_to_pay = summary["net_to_pay"]
        else:
            pd.warnings.append(
                "Plan premium is not displayed (the portal masks premiums for "
                "referral cases). Not fabricating a value."
            )
        _merge_plan_result(out, pd)
        _record_out(out, "plan.select", "observed", plan.key)

        if not acknowledge_submit_quotation:
            out.awaiting_submit_approval = True
            out.stopped_at = "awaiting_submit_approval"
            out.success = out.plan_selected and not out.errors
            out.warnings.append(
                "Stopped on Plan Details before creating the quotation. "
                "Re-run with explicit approval to continue."
            )
            _progress(out, "awaiting_submit_approval")
            return out

        # --- Approved: Submit Quotation on Plan Details → Summary ------------------
        # Live-verified (operator walkthrough): with the plan selected,
        # `#submitquotbtn` on Plan Details opens the Summary directly. Additional
        # Details is not visited. The referral button (`ReferrlBtn`) and the
        # referral dialog's Submit (`btnRefOptSubmit`) are NEVER clicked.
        _progress(out, "submit_quotation")
        submit_ctrl = await _find_submit_quotation(page)
        if submit_ctrl is None:
            out.errors.append("Submit Quotation control not found on Plan Details")
            out.stopped_at = "submit_control_missing"
            return out
        _write_done_marker(pdf_dir, job_id, None)  # guards duplicate quotations
        try:
            await submit_ctrl.scroll_into_view_if_needed()
            await submit_ctrl.click(timeout=15000)
            out.submit_clicked = True
            _record_out(out, "submit.quotation", "filled", "clicked")
        except Exception as exc:  # noqa: BLE001
            out.errors.append(f"Submit Quotation click failed: {type(exc).__name__}")
            out.stopped_at = "submit_failed"
            return out

        summary_ready = False
        for _ in range(60):
            await page.wait_for_timeout(1000)
            if await _modal_or_error_visible(page):
                note = await _read_swal_message(page)
                if note and re.search(
                    r"payment|issue\s*policy|\bbind\b", note, re.I
                ):
                    out.errors.append(
                        "Portal prompted payment/issue after Submit Quotation; stopping."
                    )
                    await _pause_then_dismiss_ok(page)
                    out.stopped_at = "payment_or_issue_prompt"
                    return out
                _record_out(out, "portal.notice.after_submit", "observed", (note or "")[:140])
                await _pause_then_dismiss_ok(page, pause_ms=800)
            try:
                text = await page.inner_text("body")
            except Exception:  # noqa: BLE001
                continue
            if re.search(vsel.SUMMARY_HEADING_RE, text, re.I):
                summary_ready = True
                break
        if not summary_ready:
            out.warnings.append(
                "Summary page ('Your Submission Details Are As Below') did not appear "
                "after Submit Quotation; capturing whatever is shown."
            )
        _progress(out, "summary")

        try:
            body = await page.inner_text("body")
        except Exception:  # noqa: BLE001
            body = ""
        reading = parse_vcc_summary_text(body[:20000])
        out.outcome = reading.outcome
        out.referral_reasons = list(reading.referral_reasons)
        if reading.quotation_reference:
            out.quotation_reference = reading.quotation_reference
        if reading.premium:
            out.net_to_pay = reading.premium
        elif reading.premium_masked:
            out.warnings.append(
                "Premium is masked by the portal (referral pricing); not captured."
            )
        if reading.product and plan.label.lower() not in reading.product.lower():
            out.errors.append(
                f"Summary product '{reading.product}' does not match {plan.label}."
            )
        out.summary_captured = bool(
            out.quotation_reference or reading.outcome != "unknown"
        )
        _write_done_marker(pdf_dir, job_id, reading)

        if reading.outcome == "referred":
            out.quotation_status = "Referred — needs underwriter review"
            out.stopped_at = "referred"
            out.warnings.append(
                "VCC quotation is a referral"
                + (": " + "; ".join(reading.referral_reasons) if reading.referral_reasons else "")
                + ". The referral was NOT submitted — nothing else was clicked."
            )
            out.success = out.summary_captured and not out.errors
            return out

        if reading.outcome == "quotation":
            out.quotation_status = "Quotation ready"
            _progress(out, "print_documents")
            if await _locate_print_documents_control(page) is None:
                out.warnings.append(
                    "No Print Documents control is shown for this quotation; "
                    "no PDF is available."
                )
                out.stopped_at = "summary_captured"
            else:
                pdf_ok = await _click_print_and_save_pdf(
                    page, out, pdf_dir=pdf_dir, job_id=job_id
                )
                if pdf_ok and out.pdf_relative_path:
                    out.pdf_relative_path = f"quotations/{job_id}/{out.pdf_relative_path}"
                out.stopped_at = "quotation_pdf_saved" if pdf_ok else "summary_captured"
            out.success = out.summary_captured and not out.errors
            return out

        out.warnings.append(
            "Summary reached but it could not be classified as a quotation or a "
            "referral. Check the portal window."
        )
        out.stopped_at = "summary_unclassified"
        return out
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            sanitize_log_message(f"VCC quotation failed: {type(exc).__name__}")
        )
        out.errors.append(f"VCC automation failed: {type(exc).__name__}")
        out.stopped_at = out.stopped_at if out.stopped_at != "start" else "failed"
        return out
    finally:
        watcher_stop.set()
        if watcher_task is not None:
            try:
                await watcher_task
            except Exception:  # noqa: BLE001
                pass
