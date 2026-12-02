"""
Fidelity Plan Details discovery (Phase A–C).

Reaches Plan Details via one authorized wizard Next click after Basic Information.
Never selects a plan, submits, prints, pays, or issues a policy.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.automation.browser.errors import PortalAutomationError
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession
from app.automation.fidelity import selectors as sel
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _dismiss_ok_modals,
    _ensure_logged_in,
    _fill_basic_info,
    _fill_step1,
    _modal_or_error_visible,
    _navigate_renew_individual,
    _pause_then_dismiss_ok,
    _proceed_and_dismiss_mulem,
    _read_swal_message,
    _record,
)
from app.automation.fidelity.case_prep import (
    FidelityBasicInfoCaseValues,
    emirates_id_digits,
)
from app.automation.fidelity.credentials import FidelityPortalSettings

logger = logging.getLogger(__name__)

# Hard-disabled actions — discovery must never touch these.
_FORBIDDEN_CLICK_RE = re.compile(
    r"submit\s*quotation|print|pay|payment|issue\s*policy|bind|confirm\s*pay",
    re.I,
)

# Portal business rules that permanently block Plan Details for this case.
# Vehicle Modified is NOT hard — it is a same-run human gate (operator Yes/No).
_HARD_PORTAL_BLOCKER_RE = re.compile(
    r"chassis\s+number\s+and\s+tcf\s+number\s+already\s+exist"
    r"|already\s+exist\s+in\s+the\s+system"
    r"|contact\s+the\s+insurance\s+company\s+directly"
    r"|no\s+claim\s+discount\s+cannot\s+be\s+more"
    r"|driving\s+licen[cs]e\s+experience"
    r"|invalid\s+emirates\s+id",
    re.I,
)

# Operator must answer in Chromium; automation waits then continues.
_HUMAN_GATE_RE = re.compile(
    r"vehicle\s+modified\s+is\s+mandatory",
    re.I,
)


def is_vehicle_modified_human_gate(message: str | None) -> bool:
    return bool(message and _HUMAN_GATE_RE.search(message))


# Portal notices that are not failures. The popup is closed with OK and the run
# continues without waiting for a person:
#  - "Only Tpl is applicable for Vehicle Age greater than 15"
#  - "Unable to Fetch Vehicle Value From E-Data" (the portal has no vehicle value)
#  - "Unable To Retrieve AutoData Details" (the portal has no make/model data)
_PLAN_RESTRICTION_RE = re.compile(
    r"only\s+tpl\s+is\s+applicable"
    r"|vehicle\s+age\s+greater\s+than"
    r"|unable\s+to\s+fetch\s+vehicle\s+value"
    r"|unable\s+to\s+retrieve\s+autodata",
    re.I,
)


def is_plan_restriction_notice(message: str | None) -> bool:
    return bool(message and _PLAN_RESTRICTION_RE.search(message))


@dataclass
class PlanDetailsDiscoveryResult:
    success: bool
    stopped_at: str
    basic_info: BasicInfoTestRunResult | None = None
    basic_info_audit: dict[str, Any] = field(default_factory=dict)
    basic_info_blockers: list[str] = field(default_factory=list)
    human_gates: list[str] = field(default_factory=list)
    next_clicked: bool = False
    plan_details_reached: bool = False
    plan_details: dict[str, Any] = field(default_factory=dict)
    coverage_preference_case: str | None = None
    coverage_preference_match: dict[str, Any] = field(default_factory=dict)
    draft_notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    discovered_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        bi = None
        if self.basic_info is not None:
            bi = {
                "success": self.basic_info.success,
                "stopped_at": self.basic_info.stopped_at,
                "mulem_error_seen": self.basic_info.mulem_error_seen,
                "mulem_dismissed": self.basic_info.mulem_dismissed,
                "chassis_autofill_observed": dict(
                    self.basic_info.chassis_autofill_observed or {}
                ),
                "field_results": [
                    {
                        "field_id": f.field_id,
                        "status": f.status,
                        "detail": f.detail,
                    }
                    for f in self.basic_info.field_results
                ],
                "errors": list(self.basic_info.errors),
                "warnings": list(self.basic_info.warnings),
                "missing_fields": list(self.basic_info.missing_fields),
            }
        return {
            "success": self.success,
            "stopped_at": self.stopped_at,
            "basic_info": bi,
            "basic_info_audit": self.basic_info_audit,
            "basic_info_blockers": self.basic_info_blockers,
            "next_clicked": self.next_clicked,
            "plan_details_reached": self.plan_details_reached,
            "plan_details": self.plan_details,
            "coverage_preference_case": self.coverage_preference_case,
            "coverage_preference_match": self.coverage_preference_match,
            "draft_notes": self.draft_notes,
            "errors": self.errors,
            "warnings": self.warnings,
            "discovered_at": self.discovered_at,
            "safety": {
                "plan_selected": False,
                "submit_clicked": False,
                "print_clicked": False,
                "payment_clicked": False,
            },
        }


async def _audit_basic_information_form(page: Any) -> dict[str, Any]:
    """Read presence/filled state of known Basic Info controls (no PII values)."""
    checks = {
        "mobile": sel.MOBILE,
        "email": sel.EMAIL,
        "nationality": sel.NATIONALITY,
        "assured_name": sel.ASSURED_NAME,
        "dob": sel.DOB_BASIC,
        "chassis": sel.CHASSIS,
        "years_without_claim": sel.YEARS_WITHOUT_CLAIM,
        "place_of_registration": sel.PLACE_OF_REG_BASIC,
        "vehicle_make": sel.VEHICLE_MAKE,
        "vehicle_model": sel.VEHICLE_MODEL,
        "vehicle_year": sel.VEHICLE_YEAR,
        "tcf_readonly": sel.TCF_BASIC_READONLY,
    }
    out: dict[str, Any] = {"fields": {}, "experience_like_controls": []}
    for name, css in checks.items():
        try:
            info = await page.locator(css).evaluate(
                """(el) => {
                  if (!el) return {present:false};
                  const tag = el.tagName;
                  const value = String(el.value || '').trim();
                  const disabled = !!el.disabled || !!el.readOnly;
                  const required = !!el.required || el.getAttribute('aria-required') === 'true';
                  let selectedText = null;
                  if (tag === 'SELECT' && el.selectedIndex >= 0) {
                    selectedText = (el.options[el.selectedIndex].textContent||'').trim();
                  }
                  return {
                    present: true,
                    tag,
                    filled: value.length > 0,
                    value_len: value.length,
                    disabled,
                    required,
                    selectedText_len: selectedText ? selectedText.length : 0,
                  };
                }"""
            )
            out["fields"][name] = info
        except Exception as exc:  # noqa: BLE001
            out["fields"][name] = {"present": False, "error": type(exc).__name__}

    # Discover experience-related labels/inputs without inventing fills
    try:
        exp = await page.evaluate(
            """() => {
              const hits = [];
              const nodes = Array.from(document.querySelectorAll('label, span, th, td, div'));
              for (const n of nodes) {
                const t = (n.innerText||'').replace(/\\s+/g,' ').trim();
                if (!t || t.length > 80) continue;
                if (/driving\\s*licen[cs]e\\s*experience|uae\\s*driving|years?\\s*of\\s*experience|licence\\s*experience/i.test(t)) {
                  const id = n.getAttribute('for') || (n.querySelector && n.querySelector('input,select')?.id) || null;
                  hits.push({text: t.slice(0,80), forId: id});
                  if (hits.length >= 12) break;
                }
              }
              const inputs = Array.from(document.querySelectorAll('input,select')).filter(el => {
                const name = `${el.id||''} ${el.name||''} ${el.getAttribute('placeholder')||''}`;
                return /exp|experience|ncd|claim/i.test(name);
              }).slice(0, 20).map(el => ({
                id: el.id || null,
                name: el.name || null,
                tag: el.tagName,
                value_len: String(el.value||'').trim().length,
              }));
              return {labelHits: hits, relatedInputs: inputs};
            }"""
        )
        out["experience_like_controls"] = exp
    except Exception as exc:  # noqa: BLE001
        out["experience_scan_error"] = type(exc).__name__

    # Verified candidate controls near NCD / licence experience (inspect only).
    out["ncd_experience_candidates"] = await page.evaluate(
        """() => {
          const ids = [
            'VehicleNcd', 'ddldrvexperience', 'DriverLicExpDt',
            'hfDrvLicExpdt', 'VehDrvExperience', 'PolAssrDrvExp'
          ];
          return ids.map(id => {
            const el = document.getElementById(id);
            if (!el) return {id, present: false};
            const base = {
              id,
              present: true,
              tag: el.tagName,
              name: el.name || null,
              type: el.getAttribute('type'),
              value_len: String(el.value||'').trim().length,
              className: (el.className||'').toString().slice(0, 80),
            };
            if (el.tagName === 'SELECT') {
              base.options = Array.from(el.options||[]).slice(0, 25).map(o => ({
                value: o.value,
                text: (o.textContent||'').replace(/\\s+/g,' ').trim().slice(0, 80),
                selected: !!o.selected,
              }));
            }
            // select2 / sibling select
            const sib = el.parentElement && el.parentElement.querySelector('select');
            if (sib && sib !== el) {
              base.siblingSelect = {
                id: sib.id || null,
                name: sib.name || null,
                options: Array.from(sib.options||[]).slice(0, 25).map(o => ({
                  value: o.value,
                  text: (o.textContent||'').replace(/\\s+/g,' ').trim().slice(0, 80),
                  selected: !!o.selected,
                })),
              };
            }
            return base;
          });
        }"""
    )
    return out


async def _portal_busy_overlay_visible(page: Any) -> bool:
    """
    True only for a real full-page busy overlay (dimmed screen + centered spinner).

    Avoid matching FileUpload / DocUpload controls whose ids contain 'load'.
    """
    try:
        return bool(
            await page.evaluate(
                """() => {
                  const vw = window.innerWidth || 0;
                  const vh = window.innerHeight || 0;
                  if (vw < 50 || vh < 50) return false;

                  const isVis = (el) => {
                    if (!el) return false;
                    const s = window.getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) {
                      return false;
                    }
                    const r = el.getBoundingClientRect();
                    return r.width > 10 && r.height > 10;
                  };

                  // jQuery BlockUI full-page dimmer (common on Fidelity)
                  const overlays = Array.from(document.querySelectorAll(
                    '.blockUI.blockOverlay, .blockUI.blockMsg'
                  ));
                  for (const el of overlays) {
                    if (!isVis(el)) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width >= vw * 0.5 && r.height >= vh * 0.4) return true;
                  }

                  // High z-index fixed/absolute layer covering most of the viewport
                  const candidates = Array.from(document.querySelectorAll('div, section'));
                  for (const el of candidates) {
                    if (!isVis(el)) continue;
                    const id = (el.id || '').toLowerCase();
                    const cls = (el.className || '').toString().toLowerCase();
                    // Skip normal form chrome (FileUpload browse rows, DocUpload buttons)
                    if (/docupload|fileupload|fakepath|browse|input-btn/.test(id + ' ' + cls)) {
                      continue;
                    }
                    const s = window.getComputedStyle(el);
                    const pos = s.position;
                    if (pos !== 'fixed' && pos !== 'absolute') continue;
                    const z = parseInt(s.zIndex, 10);
                    if (Number.isNaN(z) || z < 100) continue;
                    const r = el.getBoundingClientRect();
                    const covers =
                      r.width >= vw * 0.45 &&
                      r.height >= vh * 0.35 &&
                      r.top <= vh * 0.25;
                    if (!covers) continue;
                    // Dimmer or spinner container
                    const bg = s.backgroundColor || '';
                    const dim =
                      /rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*0?\.[1-9]/.test(bg) ||
                      /blockui|overlay|loader|spinner|loading|busy|wait|modal-backdrop/.test(
                        id + ' ' + cls
                      );
                    if (dim) return true;
                    // Centered animated bars (child count small, sits mid-screen)
                    if (
                      r.width < vw * 0.5 &&
                      r.height < vh * 0.5 &&
                      Math.abs((r.left + r.width / 2) - vw / 2) < vw * 0.25 &&
                      el.children.length > 0 &&
                      el.children.length < 20
                    ) {
                      return true;
                    }
                  }
                  return false;
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def _plan_details_step_active(page: Any) -> bool:
    """True only when wizard pane #divWizard-p-1 is actually visible/current."""
    try:
        return bool(
            await page.evaluate(
                """() => {
                  const p1 = document.getElementById('divWizard-p-1');
                  const p0 = document.getElementById('divWizard-p-0');
                  if (!p1) return false;
                  const s1 = window.getComputedStyle(p1);
                  if (s1.display === 'none' || s1.visibility === 'hidden') return false;
                  const current =
                    /\\bcurrent\\b/i.test(p1.className || '') ||
                    s1.display === 'block';
                  if (!current) return false;
                  // Prefer not counting Basic Info still marked current
                  if (p0 && /\\bcurrent\\b/i.test(p0.className || '')) {
                    const s0 = window.getComputedStyle(p0);
                    if (s0.display !== 'none') return false;
                  }
                  return true;
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def _wait_for_portal_idle_or_plan_details(
    page: Any,
    *,
    timeout_ms: int = 60_000,
    require_plan_details: bool = True,
) -> dict[str, Any]:
    """
    Wait for portal loader to clear.

    When require_plan_details=True (after Basic Info Next), also require
    #divWizard-p-1 to become the active pane before succeeding.
    """
    stepped = 0
    saw_busy = False
    idle_ms = 0
    while stepped < timeout_ms:
        busy = await _portal_busy_overlay_visible(page)
        if busy:
            saw_busy = True
            idle_ms = 0
        else:
            idle_ms += 500
        on_plan = await _plan_details_step_active(page)
        if require_plan_details:
            if on_plan and not busy:
                return {
                    "advanced": True,
                    "saw_busy": saw_busy,
                    "waited_ms": stepped,
                    "busy": False,
                }
            # Loader cleared and stayed idle, but wizard never left Basic Info
            if not busy and idle_ms >= 5_000 and stepped >= 10_000 and not on_plan:
                return {
                    "advanced": False,
                    "saw_busy": saw_busy,
                    "waited_ms": stepped,
                    "busy": False,
                }
        else:
            # Pre-Next: only need the overlay gone
            if not busy and (not saw_busy or idle_ms >= 1_000):
                return {
                    "advanced": on_plan,
                    "saw_busy": saw_busy,
                    "waited_ms": stepped,
                    "busy": False,
                }
        await page.wait_for_timeout(500)
        stepped += 500
    return {
        "advanced": await _plan_details_step_active(page),
        "saw_busy": saw_busy,
        "waited_ms": stepped,
        "busy": await _portal_busy_overlay_visible(page),
    }


async def _click_wizard_next_once(
    page: Any,
    result: PlanDetailsDiscoveryResult,
) -> bool:
    """Click wizard Next once. Never click Submit/Print/Pay."""
    # Dismiss leftover OK modals first
    for _ in range(3):
        if not await _modal_or_error_visible(page):
            break
        msg = await _read_swal_message(page)
        if msg:
            result.warnings.append(f"Modal before Next: {msg}")
            if is_vehicle_modified_human_gate(msg):
                if "vehicle_modified" not in result.human_gates:
                    result.human_gates.append("vehicle_modified")
                result.basic_info_blockers.append(msg)
                await _pause_then_dismiss_ok(page)
                return False
            if _HARD_PORTAL_BLOCKER_RE.search(msg) or re.search(
                r"required|already\s+exist", msg, re.I
            ):
                result.basic_info_blockers.append(msg)
                result.errors.append(f"Blocked before Next: {msg}")
                await _pause_then_dismiss_ok(page)
                return False
            await _pause_then_dismiss_ok(page)
        else:
            await _dismiss_ok_modals(page)
        await page.wait_for_timeout(300)

    # Brief wait if a real full-page overlay is up; never hard-block Next on this
    # (false-positive loaders previously aborted discovery before clicking).
    idle = await _wait_for_portal_idle_or_plan_details(
        page, timeout_ms=8_000, require_plan_details=False
    )
    if idle.get("busy"):
        result.warnings.append(
            "Portal overlay still detected before Basic Info Next; clicking Next anyway"
        )

    # Prefer live-evidenced <a href="#next"> before role/text heuristics.
    next_btn = page.locator(sel.WIZARD_NEXT_HREF)
    if await next_btn.count() == 0:
        next_btn = page.get_by_role("button", name=re.compile(sel.WIZARD_NEXT_RE, re.I))
    if await next_btn.count() == 0:
        next_btn = page.get_by_role("link", name=re.compile(sel.WIZARD_NEXT_RE, re.I))
    if await next_btn.count() == 0:
        next_btn = page.locator("a,button").filter(
            has_text=re.compile(r"^\s*next\s*$", re.I)
        )

    if await next_btn.count() == 0:
        result.errors.append("Wizard Next control not found on Basic Information")
        return False

    # Safety: refuse if matched control looks like submit/pay
    label = ""
    try:
        label = (await next_btn.first.inner_text()) or ""
    except Exception:  # noqa: BLE001
        label = ""
    if _FORBIDDEN_CLICK_RE.search(label):
        result.errors.append(f"Refusing to click forbidden control: {label[:60]}")
        return False

    await next_btn.first.scroll_into_view_if_needed()
    try:
        await next_btn.first.click(timeout=10000)
    except Exception:  # noqa: BLE001
        await next_btn.first.click(force=True, timeout=10000)

    result.next_clicked = True

    # Poll after Next: capture real portal alert text, show ~2s, then click OK.
    alert_msg: str | None = None
    stepped = 0
    timeout_ms = 60_000
    saw_busy = False
    while stepped < timeout_ms:
        if await _modal_or_error_visible(page):
            alert_msg = await _read_swal_message(page)
            if alert_msg:
                break
        if await _portal_busy_overlay_visible(page):
            saw_busy = True
        if await _plan_details_step_active(page) and not await _portal_busy_overlay_visible(
            page
        ):
            result.warnings.append(
                f"After Next wait: advanced=True saw_busy={saw_busy} waited_ms={stepped}"
            )
            return True
        await page.wait_for_timeout(500)
        stepped += 500
        if (
            not await _portal_busy_overlay_visible(page)
            and stepped >= 10_000
            and not await _plan_details_step_active(page)
        ):
            if await _modal_or_error_visible(page):
                alert_msg = await _read_swal_message(page)
            break

    if alert_msg:
        result.warnings.append(f"Modal after Next: {alert_msg}")
        # Always pause so the alert is visible in Chromium, then click OK
        await _pause_then_dismiss_ok(page)

        # Same-run human gate: operator answers Vehicle Modified, then Next.
        if is_vehicle_modified_human_gate(alert_msg):
            if "vehicle_modified" not in result.human_gates:
                result.human_gates.append("vehicle_modified")
            result.warnings.append(
                "Vehicle Modified requires operator Yes/No in Chromium; "
                "automation will wait and continue from Plan Details."
            )
            result.basic_info_blockers.append(alert_msg)
            # Not a fatal error — caller waits for human then continues.
            return False

        if is_plan_restriction_notice(alert_msg):
            # A portal notice (e.g. only TPL for vehicles over 15 years). The popup
            # was already closed with OK; continue without waiting for a person.
            result.warnings.append(
                f"Portal notice acknowledged automatically: {alert_msg}"
            )
            idle = await _wait_for_portal_idle_or_plan_details(
                page, timeout_ms=10_000, require_plan_details=True
            )
            if idle.get("advanced") or await _plan_details_step_active(page):
                return True
            result.errors.append(
                f"Plan Details did not open after the portal notice: {alert_msg}"
            )
            return False

        is_hard = bool(_HARD_PORTAL_BLOCKER_RE.search(alert_msg)) or bool(
            re.search(
                r"no claim discount|experience|required|invalid|cannot|already\s+exist",
                alert_msg,
                re.I,
            )
        )
        is_draft = bool(
            re.search(r"draft|saved|quotation", alert_msg, re.I)
        ) and not is_hard
        if is_draft:
            result.draft_notes.append(alert_msg)
            if await _plan_details_step_active(page):
                return True
        result.basic_info_blockers.append(alert_msg)
        result.errors.append(f"Next blocked by portal alert: {alert_msg}")
        return False

    if await _plan_details_step_active(page):
        result.warnings.append(
            f"After Next wait: advanced=True saw_busy={saw_busy} waited_ms={stepped}"
        )
        return True

    if saw_busy and not await _plan_details_step_active(page):
        msg = (
            "Portal loader stayed on FileUpload/Basic Information after Next; "
            "Plan Details pane did not open (no alert text captured)."
        )
        result.basic_info_blockers.append(msg)
        result.errors.append(msg)
        return False

    empty_docs = await _empty_fileupload_labels(page)
    msg = (
        "Wizard did not advance to Plan Details after Next "
        "(still on Basic Information). No portal alert text was captured."
    )
    if empty_docs:
        msg += " Empty FileUpload fields: " + ", ".join(empty_docs[:8])
    result.basic_info_blockers.append(msg)
    result.errors.append(msg)
    return False


async def _empty_fileupload_labels(page: Any) -> list[str]:
    """Return visible mandatory-looking FileUpload labels with empty browse inputs."""
    try:
        raw = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const out = [];
              const labels = Array.from(document.querySelectorAll(
                'label.mandatory, .control-label.mandatory, label'
              ));
              for (const lab of labels) {
                const text = norm(lab.innerText);
                if (!/mulkiya|emirates\\s*id|driving\\s*licen|ncd|hayaza|invoice|kyc|photo/i.test(text)) {
                  continue;
                }
                const forId = lab.getAttribute('for');
                let empty = true;
                if (forId) {
                  const el = document.getElementById(forId) ||
                    document.querySelector('[name=\"' + forId + '\"]');
                  if (el && el.value && String(el.value).trim()) empty = false;
                }
                // Nearby browse input
                const row = lab.closest('.form-group, .row, div') || lab.parentElement;
                if (row) {
                  const inp = row.querySelector('input[type=text], input[type=file]');
                  if (inp && inp.value && String(inp.value).trim()) empty = false;
                }
                if (empty) out.push(text.slice(0, 60));
                if (out.length >= 12) break;
              }
              return out;
            }"""
        )
        return [str(x) for x in (raw or [])]
    except Exception:  # noqa: BLE001
        return []


async def _inspect_plan_details(page: Any) -> dict[str, Any]:
    """Inventory Plan Details controls without selecting a plan."""
    return await page.evaluate(
        """() => {
          const norm = (s) => (s||'').replace(/\\s+/g,' ').trim();
          const p1 = document.getElementById('divWizard-p-1');
          const p0 = document.getElementById('divWizard-p-0');
          let onPlan = false;
          if (p1) {
            const s1 = window.getComputedStyle(p1);
            const p1Shown = s1.display !== 'none' && s1.visibility !== 'hidden';
            const p0StillCurrent = !!(p0 && /\\bcurrent\\b/i.test(p0.className||'') &&
              window.getComputedStyle(p0).display !== 'none');
            onPlan = p1Shown && /\\bcurrent\\b/i.test(p1.className||'') && !p0StillCurrent;
            if (!onPlan && p1Shown && s1.display === 'block' && !p0StillCurrent) onPlan = true;
          }

          const wizardTabs = Array.from(
            document.querySelectorAll('#divWizard a, #divWizard li, .wizard a, .nav-tabs a, [role=tab]')
          ).slice(0, 20).map(el => ({
            text: norm(el.innerText).slice(0, 60),
            id: el.id || null,
            href: el.getAttribute('href'),
            className: (el.className||'').toString().slice(0, 80),
            ariaSelected: el.getAttribute('aria-selected'),
          }));

          // Prefer controls inside the Plan Details pane when active
          const root = (onPlan && p1) ? p1 : document;
          const radios = Array.from(root.querySelectorAll('input[type=radio]'))
            .slice(0, 80)
            .map(el => {
              let label = '';
              if (el.id) {
                const lab = document.querySelector(`label[for=\"${el.id}\"]`);
                if (lab) label = norm(lab.innerText);
              }
              if (!label && el.parentElement) label = norm(el.parentElement.innerText).slice(0, 120);
              return {
                id: el.id || null,
                name: el.name || null,
                value: el.value || null,
                checked: !!el.checked,
                label: label.slice(0, 120),
              };
            });

          const selects = Array.from(root.querySelectorAll('select'))
            .slice(0, 40)
            .map(el => ({
              id: el.id || null,
              name: el.name || null,
              optionCount: el.options ? el.options.length : 0,
              options: Array.from(el.options||[]).slice(0, 30).map(o => ({
                value: o.value,
                text: norm(o.textContent).slice(0, 100),
                selected: !!o.selected,
              })),
            }));

          const checkboxes = Array.from(root.querySelectorAll('input[type=checkbox]'))
            .slice(0, 40)
            .map(el => {
              let label = '';
              if (el.id) {
                const lab = document.querySelector(`label[for=\"${el.id}\"]`);
                if (lab) label = norm(lab.innerText);
              }
              return {
                id: el.id || null,
                name: el.name || null,
                checked: !!el.checked,
                label: label.slice(0, 100),
              };
            });

          const buttons = Array.from(document.querySelectorAll('a,button'))
            .map(el => norm(el.innerText).slice(0, 80))
            .filter(t => t && /next|previous|submit|print|pay|plan|quotation/i.test(t))
            .slice(0, 30);

          // Cards / plan-like clickable blocks (pane-scoped when on Plan Details)
          const planCards = Array.from(root.querySelectorAll(
            '[class*=\"plan\"], [class*=\"Plan\"], [class*=\"cover\"], [class*=\"Cover\"], .card, .panel'
          )).slice(0, 40).map(el => ({
            tag: el.tagName,
            id: el.id || null,
            className: (el.className||'').toString().slice(0, 100),
            text: norm(el.innerText).slice(0, 160),
          })).filter(c => /comprehensive|third\\s*party|tpl|agency|garage|plan|cover|quote|reference/i.test(c.text));

          const headings = Array.from((onPlan && p1 ? p1 : document).querySelectorAll(
            'h1,h2,h3,h4,.page-title,.wizard-title,.section-title'
          ))
            .map(el => norm(el.innerText).slice(0, 80))
            .filter(Boolean)
            .slice(0, 15);

          return {
            onPlanDetailsHint: onPlan,
            planPaneDisplay: p1 ? window.getComputedStyle(p1).display : null,
            planPaneClass: p1 ? (p1.className||'').toString().slice(0, 80) : null,
            basicPaneDisplay: p0 ? window.getComputedStyle(p0).display : null,
            headings,
            wizardTabs,
            radios,
            selects,
            checkboxes,
            navButtons: buttons,
            planCards,
            urlPath: (location.pathname||'') + (location.hash||''),
          };
        }"""
    )


def _compare_coverage_preference(
    case_pref: str | None, plan_details: dict[str, Any]
) -> dict[str, Any]:
    labels: list[str] = []
    for r in plan_details.get("radios") or []:
        if r.get("label"):
            labels.append(str(r["label"]))
        if r.get("value"):
            labels.append(str(r["value"]))
    for s in plan_details.get("selects") or []:
        for o in s.get("options") or []:
            if o.get("text"):
                labels.append(str(o["text"]))
            if o.get("value"):
                labels.append(str(o["value"]))
    for c in plan_details.get("planCards") or []:
        if c.get("text"):
            labels.append(str(c["text"]))

    uniq = []
    seen = set()
    for lab in labels:
        key = lab.casefold()
        if key and key not in seen:
            seen.add(key)
            uniq.append(lab)

    pref = (case_pref or "").strip()
    match = None
    if pref:
        pref_key = pref.casefold()
        for lab in uniq:
            if pref_key in lab.casefold() or lab.casefold() in pref_key:
                match = lab
                break
    return {
        "case_coverage_preference": case_pref,
        "case_preference_present": bool(pref),
        "available_plan_labels_sample": uniq[:40],
        "matched_label": match,
        "notes": (
            "coverage_preference is empty on case — no auto-match possible"
            if not pref
            else (
                "exact/partial label match found among discovered options"
                if match
                else "no matching plan label found for coverage_preference"
            )
        ),
    }


async def run_plan_details_discovery(
    *,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    values: FidelityBasicInfoCaseValues,
    coverage_preference: str | None,
) -> PlanDetailsDiscoveryResult:
    """
    Basic Information → audit → Next once → Plan Details inspect.

    Stops without selecting a plan or clicking Submit/Print/Pay.
    """
    out = PlanDetailsDiscoveryResult(
        success=False,
        stopped_at="start",
        coverage_preference_case=coverage_preference,
    )
    bi = BasicInfoTestRunResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
        missing_fields=list(values.missing_required),
    )
    out.basic_info = bi

    if values.missing_required:
        out.errors.append(
            "Required case fields missing; refusing discovery: "
            + ", ".join(values.missing_required)
        )
        out.stopped_at = "case_incomplete"
        return out

    page = await session.new_page()
    try:
        await _ensure_logged_in(page, session, portal, bi)
        bi.stopped_at = "logged_in"

        await _navigate_renew_individual(page)
        bi.stopped_at = "renew_individual"
        _record(bi, "nav.renew_individual", "filled")

        await _fill_step1(page, values, bi)
        if bi.errors:
            bi.stopped_at = "step1_validation_blocked"
            out.stopped_at = "step1_blocked"
            out.errors.extend(bi.errors)
            return out
        bi.stopped_at = "step1_filled"

        await _proceed_and_dismiss_mulem(
            page,
            bi,
            expected_emirates_id_digits=emirates_id_digits(values.emirates_id),
        )
        if not bi.basic_info_reached:
            out.stopped_at = bi.stopped_at or "after_proceed"
            out.errors.extend(bi.errors)
            out.warnings.extend(bi.warnings)
            return out

        await _fill_basic_info(page, values, bi)
        bi.stopped_at = "basic_information_filled_before_next"
        bi.success = len(bi.errors) == 0
        out.warnings.extend(bi.warnings)
        out.errors.extend(list(bi.errors))

        # Phase A audit
        out.basic_info_audit = await _audit_basic_information_form(page)
        empty_required = [
            name
            for name, info in (out.basic_info_audit.get("fields") or {}).items()
            if name
            in {
                "mobile",
                "email",
                "nationality",
                "assured_name",
                "dob",
                "chassis",
                "years_without_claim",
                "place_of_registration",
                "vehicle_make",
                "vehicle_model",
            }
            and info.get("present")
            and not info.get("filled")
        ]
        if empty_required:
            out.basic_info_blockers.append(
                "Empty Basic Info fields before Next: " + ", ".join(empty_required)
            )
            out.warnings.append(
                "Some Basic Info fields appear empty; Next may be blocked by portal validation."
            )

        if bi.errors:
            out.stopped_at = "basic_info_errors"
            out.success = False
            logger.info(
                sanitize_log_message(
                    "Plan Details discovery stopped: Basic Info has errors; Next not clicked"
                )
            )
            return out

        # Phase B — one Next only
        out.draft_notes.append(
            "Proceed to Quote / wizard Next may create or update a live draft "
            "on Fidelity; discovery does not submit or pay."
        )
        ok = await _click_wizard_next_once(page, out)
        if not ok:
            out.stopped_at = "next_blocked"
            out.success = False
            # Still capture DOM for debugging (may still be FileUpload/Basic Info)
            try:
                out.plan_details = await _inspect_plan_details(page)
            except Exception:  # noqa: BLE001
                pass
            out.plan_details_reached = False
            return out

        out.stopped_at = "after_next"
        await page.wait_for_timeout(800)

        # Phase C — inspect only (pane must be active; no plan select)
        plan = await _inspect_plan_details(page)
        out.plan_details = plan
        out.plan_details_reached = bool(plan.get("onPlanDetailsHint")) or (
            await _plan_details_step_active(page)
        )
        if not out.plan_details_reached:
            out.errors.append(
                "Post-Next inspection: Plan Details pane is not the active wizard step"
            )
            out.basic_info_blockers.append("plan_details_pane_not_active")

        out.coverage_preference_match = _compare_coverage_preference(
            coverage_preference, plan
        )
        out.stopped_at = (
            "plan_details_inspected"
            if out.plan_details_reached
            else "after_next_unconfirmed_stage"
        )
        out.success = (
            out.next_clicked
            and out.plan_details_reached
            and len(out.errors) == 0
        )
        _record(bi, "safety.plan_not_selected", "observed", "discovery_only")
        logger.info(
            sanitize_log_message(
                f"Plan Details discovery finished success={out.success} "
                f"reached={out.plan_details_reached} stopped_at={out.stopped_at}"
            )
        )
        return out
    except PortalAutomationError as exc:
        out.errors.append(str(exc))
        out.stopped_at = exc.stage or out.stopped_at
        return out
    except Exception as exc:  # noqa: BLE001
        out.errors.append(f"Discovery failed: {type(exc).__name__}")
        logger.exception(
            sanitize_log_message(f"Plan Details discovery failed: {type(exc).__name__}")
        )
        return out
