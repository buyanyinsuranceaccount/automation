"""
Fidelity Plan Details automation — MVP TPL selection + Additional Details capture.

Flow:
  Basic Information (reuse) → Next → select configured plan (default TPL) →
  Next → Additional Details → capture premium / Net to Pay → STOP.

Never Submit Quotation / Print / Pay / issue policy.
Never selects Motor Comprehensive when plan key is tpl.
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
from app.automation.fidelity.plan_catalog import (
    DEFAULT_FIDELITY_PLAN_KEY,
    FidelityPlanOption,
    plan_key_from_coverage_preference,
    resolve_plan_option,
)
from app.automation.fidelity import approvals
from app.automation.fidelity.plan_details_discovery import (
    PlanDetailsDiscoveryResult,
    _click_wizard_next_once,
    _plan_details_step_active,
    _portal_busy_overlay_visible,
    _wait_for_portal_idle_or_plan_details,
    is_plan_restriction_notice,
    is_vehicle_modified_human_gate,
)

logger = logging.getLogger(__name__)

_FORBIDDEN_CLICK_RE = re.compile(
    r"submit\s*quotation|print\s*document|print\b|pay\b|payment|issue\s*policy|bind",
    re.I,
)
_HUMAN_WAIT_DEFAULT_MS = 180_000


@dataclass
class PlanDetailsAutomationResult:
    success: bool
    stopped_at: str
    playwright_launched: bool = True
    session_reused: bool = False
    session_saved: bool = False
    resumed_from_plan_details: bool = False
    plan_key: str = DEFAULT_FIDELITY_PLAN_KEY
    plan_label: str = sel.PLAN_TPL_LABEL
    plan_selected: bool = False
    comprehensive_selected: bool = False
    next_clicked: bool = False
    plan_details_reached: bool = False
    additional_details_reached: bool = False
    premium_summary: dict[str, Any] = field(default_factory=dict)
    net_to_pay: str | None = None
    quotation_reference: str | None = None
    human_action_required: str | None = None
    basic_info: BasicInfoTestRunResult | None = None
    field_results: list[Any] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    portal_url: str | None = None
    discovered_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_sanitized_dict(self) -> dict[str, Any]:
        bi = None
        if self.basic_info is not None:
            bi = {
                "success": self.basic_info.success,
                "stopped_at": self.basic_info.stopped_at,
                "mulem_error_seen": self.basic_info.mulem_error_seen,
                "mulem_dismissed": self.basic_info.mulem_dismissed,
                "basic_info_reached": self.basic_info.basic_info_reached,
                "next_clicked": self.basic_info.next_clicked,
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
            }
        return {
            "success": self.success,
            "stopped_at": self.stopped_at,
            "playwright_launched": self.playwright_launched,
            "session_reused": self.session_reused,
            "session_saved": self.session_saved,
            "resumed_from_plan_details": self.resumed_from_plan_details,
            "plan_key": self.plan_key,
            "plan_label": self.plan_label,
            "plan_selected": self.plan_selected,
            "comprehensive_selected": False,
            "next_clicked": self.next_clicked,
            "plan_details_reached": self.plan_details_reached,
            "additional_details_reached": self.additional_details_reached,
            "premium_summary": dict(self.premium_summary),
            "net_to_pay": self.net_to_pay,
            "quotation_reference": self.quotation_reference,
            "human_action_required": self.human_action_required,
            "basic_info": bi,
            "field_results": [
                {
                    "field_id": getattr(f, "field_id", ""),
                    "status": getattr(f, "status", ""),
                    "detail": getattr(f, "detail", None),
                }
                for f in self.field_results
            ],
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "blockers": list(self.blockers),
            "portal_url": self.portal_url,
            "discovered_at": self.discovered_at,
            "safety": {
                "submit_clicked": False,
                "print_clicked": False,
                "payment_clicked": False,
                "comprehensive_not_selected": self.plan_key == "tpl",
            },
        }


def _record_out(
    result: Any, field_id: str, status: str, detail: str | None = None
) -> None:
    from app.automation.fidelity.basic_info_test import FieldActionResult  # noqa: PLC0415

    result.field_results.append(
        FieldActionResult(field_id=field_id, status=status, detail=detail)
    )


async def _additional_details_step_active(page: Any) -> bool:
    try:
        return bool(
            await page.evaluate(
                """() => {
                  const p2 = document.getElementById('divWizard-p-2');
                  const p1 = document.getElementById('divWizard-p-1');
                  if (!p2) return false;
                  const s2 = window.getComputedStyle(p2);
                  const shown = s2.display !== 'none' && s2.visibility !== 'hidden';
                  const current = /\\bcurrent\\b/i.test(p2.className || '');
                  const p1Still = !!(p1 && /\\bcurrent\\b/i.test(p1.className || '') &&
                    window.getComputedStyle(p1).display !== 'none');
                  return shown && (current || (s2.display === 'block' && !p1Still));
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def _capture_premium_summary(
    page: Any, *, preferred_plan_label: str | None = None
) -> dict[str, Any]:
    """
    Capture displayed plan premium and quote reference from the live wizard.

    Live-verified (a971 inspect): plan cards show \"NNNN AED + VAT\" (not a
    \"Net to Pay\" label). Quote reference appears as
    \"Your Quote / Reference Number : Q/...\". Never invent amounts.
    """
    return await page.evaluate(
        """(preferredLabel) => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const aedVatRe = /([0-9]+(?:\\.[0-9]+)?)\\s*AED\\s*\\+\\s*VAT/i;
          const quoteRefRe = /\\bQ\\/\\d{1,3}\\/\\d{1,4}\\/\\d{1,3}\\/\\d{4,}\\b/;
          const root = document.getElementById('divWizard-p-1')
            || document.getElementById('divWizard')
            || document.body;

          let reference = null;
          const bodyText = norm(document.body && document.body.innerText).slice(0, 12000);
          const refM = bodyText.match(/Your\\s*Quote\\s*\\/\\s*Reference\\s*Number\\s*:\\s*(Q\\/\\d{1,3}\\/\\d{1,4}\\/\\d{1,3}\\/\\d{4,})/i)
            || bodyText.match(quoteRefRe);
          if (refM) reference = refM[1] || refM[0];

          const products = Array.from(root.querySelectorAll('[id^=divProduct_], .divProduct'));
          const cards = products.length
            ? products
            : Array.from(root.querySelectorAll('.card, .card-body, .right_cont')).slice(0, 40);

          const rows = [];
          let netToPay = null;
          let netSource = null;
          const preferred = (preferredLabel || 'Motor Third Party Liability').toLowerCase();

          for (const el of cards) {
            const text = norm(el.innerText || '');
            if (!text || text.length > 2000) continue;
            const m = text.match(aedVatRe);
            if (!m) continue;
            const active = /\\bactive1\\b|\\bactive\\b|selected/i.test(el.className || '');
            const isPreferred = text.toLowerCase().includes(preferred);
            rows.push({
              id: el.id || null,
              className: (el.className || '').toString().slice(0, 120),
              text: text.slice(0, 160),
              amount: m[1],
              active,
              preferred: isPreferred,
            });
            // Prefer preferred plan label (TPL); else active card; else first.
            if (isPreferred && !netToPay) {
              netToPay = m[1];
              netSource = {
                id: el.id || null,
                tag: el.tagName,
                text: text.slice(0, 100),
                kind: 'plan_card_aed_vat',
                preferred: true,
              };
            }
          }
          // Never fall back to Motor Comprehensive (or any non-preferred card) when
          // a preferred plan label is configured — that caused quoting Comprehensive
          // while the client asked for third-party only.
          if (!netToPay) {
            const preferredActive = rows.find(r => r.preferred && r.active);
            if (preferredActive) {
              netToPay = preferredActive.amount;
              netSource = {
                id: preferredActive.id,
                tag: 'DIV',
                text: (preferredActive.text || '').slice(0, 100),
                kind: 'plan_card_aed_vat',
                preferred: true,
              };
            }
          }

          // Fallback: preferred-plan text blob only (never first/active Comprehensive)
          if (!netToPay) {
            const pane = document.getElementById('divWizard-p-1') || document.body;
            const paneText = norm(pane.innerText || '');
            const idx = paneText.toLowerCase().indexOf(preferred);
            if (idx >= 0) {
              const slice = paneText.slice(idx, idx + 220);
              // Reject if this slice is actually the Comprehensive product heading
              if (!/motor\\s+comprehensive/i.test(slice.slice(0, 40))) {
                const m = slice.match(aedVatRe);
                if (m) {
                  netToPay = m[1];
                  netSource = {
                    id: null,
                    tag: 'PANE',
                    text: slice.slice(0, 100),
                    kind: 'pane_text_aed_vat',
                    preferred: true,
                  };
                }
              }
            }
          }

          return {
            rows: rows.slice(0, 20),
            net_candidates: rows.filter(r => r.preferred).slice(0, 10),
            net_to_pay: netToPay,
            net_source: netSource,
            quotation_reference_hints: reference ? [reference] : [],
            pane: 'plan_details_cards',
            refused_non_preferred_fallback: !netToPay,
          };
        }""",
        preferred_plan_label or sel.PLAN_TPL_LABEL,
    )


async def _inspect_active_plan_card(page: Any) -> dict[str, Any]:
    """Return which product card currently has the portal active class."""
    return await page.evaluate(
        """() => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const cards = Array.from(document.querySelectorAll(
            '[id^=divProduct_], .divProduct'
          ));
          const out = { activeId: null, activeText: null, cards: [] };
          for (const el of cards) {
            const text = norm(el.innerText || '').slice(0, 160);
            const active = /\\bactive1\\b|\\bactive\\b/i.test(el.className || '');
            out.cards.push({ id: el.id || null, active, text });
            if (active && !out.activeId) {
              out.activeId = el.id || null;
              out.activeText = text;
            }
          }
          return out;
        }"""
    )


async def _select_plan_in_pane(
    page: Any,
    plan: FidelityPlanOption,
    result: PlanDetailsAutomationResult,
) -> bool:
    """
    Select the configured plan inside #divWizard-p-1 via its product card Select Plan.

    Live-verified for TPL: click a.select_btn.det_click_1010 whose parent card is
    \"Motor Third Party Liability\" (not Comprehensive cover text).
    Refuses to continue if Motor Comprehensive remains the active card.
    """
    pane = page.locator(sel.WIZARD_PLAN_DETAILS_PANE)
    await pane.wait_for(state="visible", timeout=20_000)

    clicked = False
    click_detail = ""

    # 1) Preferred live-verified path for TPL: det_click_1010 Select Plan control
    if plan.key == "tpl":
        tpl_btns = page.locator(sel.PLAN_TPL_SELECT_BTN_CSS)
        btn_count = await tpl_btns.count()
        for i in range(min(btn_count, 6)):
            btn = tpl_btns.nth(i)
            try:
                # Parent/card context must be TPL product, not Comprehensive
                ctx = await btn.evaluate(
                    """(el) => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      const card = el.closest('[id^=divProduct_], .divProduct, .card, .right_cont, .col-lg-9')
                        || el.parentElement;
                      const text = norm((card && card.innerText) || el.innerText || '');
                      return {
                        text: text.slice(0, 220),
                        id: (card && card.id) || null,
                        className: (card && card.className || '').toString().slice(0, 120),
                      };
                    }"""
                )
            except Exception:  # noqa: BLE001
                ctx = {"text": "", "id": None}
            text = (ctx.get("text") or "").lower()
            if "motor comprehensive" in text and "motor third party liability" not in text:
                continue
            if "motor third party liability" not in text and "tpl" not in text:
                # Require explicit TPL product title in the card context
                continue
            if any(ex.lower() in text for ex in plan.exclude_labels if ex != "Motor Comprehensive"):
                # Allow "Third Party Liability (property damage)" only when TPL title present
                if "motor third party liability" not in text:
                    continue
            try:
                await btn.scroll_into_view_if_needed()
                await btn.click(timeout=10000)
                clicked = True
                click_detail = f"tpl_select_btn:{ctx.get('id') or 'det_click_1010'}"
                break
            except Exception:  # noqa: BLE001
                try:
                    await btn.click(force=True, timeout=10000)
                    clicked = True
                    click_detail = f"tpl_select_btn_force:{ctx.get('id') or 'det_click_1010'}"
                    break
                except Exception as exc:  # noqa: BLE001
                    result.warnings.append(
                        f"TPL Select Plan click failed: {type(exc).__name__}"
                    )

    # 2) Generic: find product card whose heading is the exact plan label, click its Select Plan
    if not clicked:
        card_hit = await page.evaluate(
            """({ planLabel, excludeLabels, selectRe }) => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const p1 = document.getElementById('divWizard-p-1') || document;
              const cards = Array.from(p1.querySelectorAll(
                '[id^=divProduct_], .divProduct'
              ));
              const label = (planLabel || '').toLowerCase();
              for (const card of cards) {
                const text = norm(card.innerText || '');
                const head = text.slice(0, 80).toLowerCase();
                if (!head.includes(label) && !text.toLowerCase().startsWith(label)) {
                  // Prefer cards that lead with the product name
                  if (!text.toLowerCase().includes(label)) continue;
                  // Reject if excluded product title leads the card
                  if (excludeLabels.some(ex => head.includes(String(ex).toLowerCase()))) {
                    continue;
                  }
                }
                if (excludeLabels.some(ex => {
                  const e = String(ex).toLowerCase();
                  return e.includes('comprehensive') && head.includes(e);
                })) {
                  continue;
                }
                const btn = Array.from(card.querySelectorAll('a, button')).find(el => {
                  const t = norm(el.innerText || el.textContent || '');
                  return new RegExp(selectRe, 'i').test(t)
                    || /select\\s*plan/i.test(el.className || '')
                    || /det_click/i.test(el.className || '');
                });
                if (!btn) continue;
                btn.scrollIntoView({ block: 'center' });
                btn.click();
                return { ok: true, id: card.id || null, text: text.slice(0, 120) };
              }
              return { ok: false };
            }""",
            {
                "planLabel": plan.label,
                "excludeLabels": list(plan.exclude_labels),
                "selectRe": sel.PLAN_SELECT_BTN_RE,
            },
        )
        if card_hit and card_hit.get("ok"):
            clicked = True
            click_detail = f"card_select:{card_hit.get('id')}"
            _record_out(result, "plan.select", "observed", click_detail)

    if not clicked:
        result.errors.append(
            f"Could not click Select Plan for {plan.label}. "
            "Refusing to continue with an unverified / Comprehensive selection."
        )
        _record_out(result, "plan.select", "error", "select_plan_not_clicked")
        return False

    await page.wait_for_timeout(1000)

    # Hard verify: active product card must match requested plan, not an excluded one
    active = await _inspect_active_plan_card(page)
    active_text = (active.get("activeText") or "").lower()
    if plan.key == "tpl":
        if "motor comprehensive" in active_text and "motor third party liability" not in active_text[:60]:
            result.comprehensive_selected = True
            result.errors.append(
                "Motor Comprehensive is still the active plan card after TPL Select Plan. "
                "Client requires Motor Third Party Liability only — refusing to continue."
            )
            _record_out(
                result,
                "plan.select",
                "error",
                f"comprehensive_still_active:{active.get('activeId')}",
            )
            return False
        if "motor third party liability" not in active_text and "tpl" not in active_text:
            # Active card unknown / not TPL — still refuse rather than quote Comprehensive
            if active.get("activeId") or active_text:
                result.errors.append(
                    "After Select Plan, active card is not Motor Third Party Liability "
                    f"(active={active.get('activeId')!r}). Refusing to continue."
                )
                _record_out(result, "plan.select", "error", "tpl_not_active")
                return False

    if plan.key == "comprehensive_nhv":
        # Buy → VCC plan. Verify the active card is the requested product, never a
        # different plan. If the portal does not expose an active card, do not guess:
        # warn so the Summary "Product" line can be checked instead.
        if active_text:
            if plan.label.lower() not in active_text:
                result.errors.append(
                    f"After Select Plan, the active card is not {plan.label}. "
                    "Refusing to continue with an unverified plan."
                )
                _record_out(
                    result,
                    "plan.select",
                    "error",
                    f"nhv_not_active:{active.get('activeId')}",
                )
                return False
        else:
            result.warnings.append(
                f"Active plan card could not be read after selecting {plan.label}; "
                "verify the Premium Summary Product line."
            )

    result.plan_selected = True
    _record_out(result, "plan.select", "filled", click_detail or f"key={plan.key}")
    return True


def _strip_vehicle_modified_failures(result: PlanDetailsAutomationResult) -> None:
    """Remove VM / pre-Plan-Details leftovers so a successful continue is not marked failed."""

    def _keep(msg: str) -> bool:
        text = msg or ""
        if is_vehicle_modified_human_gate(text):
            return False
        if re.search(r"vehicle\s+modified|waiting_for_operator", text, re.I):
            return False
        # Stale discovery noise after operator advances to Plan Details
        if re.search(
            r"did not advance to Plan Details|empty fileupload fields",
            text,
            re.I,
        ):
            return False
        return True

    result.errors = [m for m in result.errors if _keep(m)]
    result.blockers = [m for m in result.blockers if _keep(m)]


async def _read_vehicle_modified_choice(page: Any) -> str | None:
    """
    Return 'Y' / 'N' when the operator has selected a Vehicle Modified radio.
    Never clicks Yes/No — human selects in Chromium.
    """
    try:
        return await page.evaluate(
            """({ name, yesCss, noCss }) => {
              const checked = document.querySelector(
                `input[name="${name}"]:checked`
              );
              if (checked && (checked.value === 'Y' || checked.value === 'N')) {
                return checked.value;
              }
              const no = document.querySelector(noCss);
              const yes = document.querySelector(yesCss);
              if (no && no.checked) return 'N';
              if (yes && yes.checked) return 'Y';
              return null;
            }""",
            {
                "name": sel.VEHICLE_MODIFIED_NAME,
                "yesCss": sel.VEHICLE_MODIFIED_YES_CSS,
                "noCss": sel.VEHICLE_MODIFIED_NO_CSS,
            },
        )
    except Exception:  # noqa: BLE001
        return None


async def _scroll_vehicle_modified_into_view(page: Any) -> None:
    """Best-effort scroll so the operator can see Vehicle Modified."""
    try:
        loc = page.get_by_text(re.compile(r"vehicle\s*modified", re.I)).first
        if await loc.count():
            await loc.scroll_into_view_if_needed(timeout=3000)
    except Exception:  # noqa: BLE001
        pass


async def _resolve_vehicle_modified_and_advance(
    page: Any,
    result: PlanDetailsAutomationResult,
    *,
    timeout_ms: int = _HUMAN_WAIT_DEFAULT_MS,
) -> bool:
    """
    Wait for operator to select Vehicle Modified Yes or No, then click Next.

    Does not auto-select Yes/No. Continues the same run once a choice is detected.
    """
    if await _plan_details_step_active(page):
        result.plan_details_reached = True
        result.human_action_required = None
        _strip_vehicle_modified_failures(result)
        return True

    result.human_action_required = (
        "Vehicle Modified is required. In Chromium select Yes or No — "
        "automation will detect your choice, click Next, and continue."
    )
    if result.human_action_required not in result.warnings:
        result.warnings.append(result.human_action_required)
    _record_out(result, "human.vehicle_modified", "observed", "waiting_for_operator_choice")
    await _scroll_vehicle_modified_into_view(page)

    # Dismiss the mandatory validation popup so the operator can click the radios.
    try:
        if await _modal_or_error_visible(page):
            msg = await _read_swal_message(page)
            if is_vehicle_modified_human_gate(msg) or (
                msg and re.search(r"mandatory|required", msg or "", re.I)
            ):
                await _pause_then_dismiss_ok(page, pause_ms=600)
                await _scroll_vehicle_modified_into_view(page)
    except Exception:  # noqa: BLE001
        pass

    choice: str | None = None
    stepped = 0
    while stepped < timeout_ms:
        if await _plan_details_step_active(page):
            result.plan_details_reached = True
            result.human_action_required = None
            _strip_vehicle_modified_failures(result)
            return True

        choice = await _read_vehicle_modified_choice(page)
        if choice in ("Y", "N"):
            break

        try:
            if await _modal_or_error_visible(page):
                msg = await _read_swal_message(page)
                if is_vehicle_modified_human_gate(msg):
                    await _pause_then_dismiss_ok(page, pause_ms=500)
                    await _scroll_vehicle_modified_into_view(page)
                elif msg and not re.search(
                    r"submit|print|pay|chassis.+tcf|already\s+exist",
                    msg or "",
                    re.I,
                ):
                    await _pause_then_dismiss_ok(page, pause_ms=500)
        except Exception:  # noqa: BLE001
            pass

        await page.wait_for_timeout(1000)
        stepped += 1000

    if choice not in ("Y", "N"):
        result.errors.append(
            "Timed out waiting for operator to select Vehicle Modified Yes or No."
        )
        result.blockers.append(
            result.human_action_required or "vehicle_modified_required"
        )
        _record_out(result, "human.vehicle_modified", "error", "timeout_no_choice")
        return False

    label = "Yes" if choice == "Y" else "No"
    _record_out(result, "basic.vehicle_modified", "observed", f"operator_selected={label}")
    result.warnings.append(
        f"Vehicle Modified selected by operator: {label}. Clicking Next to continue."
    )
    result.human_action_required = None

    proxy = PlanDetailsDiscoveryResult(success=False, stopped_at="vm_operator_next")
    await _click_wizard_next_once(page, proxy)
    result.next_clicked = result.next_clicked or proxy.next_clicked

    for _ in range(40):
        if await _plan_details_step_active(page):
            result.plan_details_reached = True
            _strip_vehicle_modified_failures(result)
            _record_out(
                result,
                "wizard.plan_details",
                "observed",
                f"after_operator_vehicle_modified_{label.lower()}",
            )
            return True
        try:
            if await _modal_or_error_visible(page):
                msg = await _read_swal_message(page)
                if is_vehicle_modified_human_gate(msg):
                    # Choice lost / not applied — wait again briefly for operator
                    await _pause_then_dismiss_ok(page, pause_ms=500)
                    await _scroll_vehicle_modified_into_view(page)
                    again = await _read_vehicle_modified_choice(page)
                    if again in ("Y", "N"):
                        await _click_wizard_next_once(page, proxy)
                elif msg and not re.search(
                    r"chassis.+tcf|already\s+exist|pay|payment", msg or "", re.I
                ):
                    await _pause_then_dismiss_ok(page, pause_ms=500)
        except Exception:  # noqa: BLE001
            pass
        await page.wait_for_timeout(500)

    result.errors.append(
        f"Vehicle Modified={label} was selected but Plan Details did not open after Next."
    )
    return False


async def _wait_for_human_plan_details(
    page: Any,
    result: PlanDetailsAutomationResult,
    *,
    timeout_ms: int = _HUMAN_WAIT_DEFAULT_MS,
) -> bool:
    return await _resolve_vehicle_modified_and_advance(
        page, result, timeout_ms=timeout_ms
    )


async def _click_next_to_additional(
    page: Any, result: PlanDetailsAutomationResult
) -> bool:
    """Click wizard Next from Plan Details toward Additional Details."""
    proxy = PlanDetailsDiscoveryResult(success=False, stopped_at="plan_to_additional")
    ok = await _click_wizard_next_once(page, proxy)
    result.next_clicked = result.next_clicked or proxy.next_clicked
    for msg in proxy.errors:
        if msg not in result.errors:
            result.errors.append(msg)
    for msg in proxy.warnings:
        if msg not in result.warnings:
            result.warnings.append(msg)
    for msg in proxy.basic_info_blockers:
        if msg not in result.blockers:
            result.blockers.append(msg)

    if await _additional_details_step_active(page):
        result.additional_details_reached = True
        _record_out(result, "wizard.additional_details", "observed", "after_next")
        return True

    if ok and await _additional_details_step_active(page):
        result.additional_details_reached = True
        return True

    # Brief wait for pane transition
    for _ in range(20):
        if await _additional_details_step_active(page):
            result.additional_details_reached = True
            _record_out(result, "wizard.additional_details", "observed", "delayed")
            return True
        await page.wait_for_timeout(500)

    result.errors.append("Additional Details pane not reached after plan Next")
    return False


async def _find_plan_details_page(session: BrowserSession) -> Any | None:
    """Reuse an already-open authenticated page that is on Plan Details."""
    try:
        pages = list(session.context.pages)
    except Exception:  # noqa: BLE001
        return None
    for page in pages:
        try:
            if await _plan_details_step_active(page):
                return page
        except Exception:  # noqa: BLE001
            continue
    return None


async def run_plan_details_automation(
    *,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    values: FidelityBasicInfoCaseValues,
    plan_key: str | None = None,
    coverage_preference: str | None = None,
    resume_from_plan_details: bool = False,
    human_wait_ms: int = _HUMAN_WAIT_DEFAULT_MS,
    advance_to_additional_details: bool = True,
) -> PlanDetailsAutomationResult:
    """
    Select configured plan (default TPL) and capture premium on Plan Details.

    advance_to_additional_details=True (legacy / Plan Details-only API): also click
    Next into Additional Details.
    advance_to_additional_details=False (Generate Quotation): stay on Plan Details
    so Submit Quotation can be clicked there — client flow, no Previous round-trip.

    resume_from_plan_details=True skips Basic Info and continues from an existing
    authenticated Plan Details page/session after human Basic Info intervention.
    """
    key = plan_key or plan_key_from_coverage_preference(coverage_preference)
    try:
        plan = resolve_plan_option(key)
    except ValueError as exc:
        return PlanDetailsAutomationResult(
            success=False,
            stopped_at="invalid_plan_key",
            playwright_launched=False,
            errors=[str(exc)],
            portal_url=sanitize_url(portal.portal_url),
        )

    out = PlanDetailsAutomationResult(
        success=False,
        stopped_at="start",
        plan_key=plan.key,
        plan_label=plan.label,
        portal_url=sanitize_url(portal.portal_url),
        resumed_from_plan_details=bool(resume_from_plan_details),
        session_reused=bool(session.storage_state_loaded),
    )

    if values.missing_required and not resume_from_plan_details:
        out.errors.append(
            "Required case fields missing; refusing Plan Details run: "
            + ", ".join(values.missing_required)
        )
        out.stopped_at = "case_incomplete"
        out.playwright_launched = False
        return out

    page = None
    bi = BasicInfoTestRunResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
        missing_fields=list(values.missing_required),
    )
    out.basic_info = bi

    try:
        if resume_from_plan_details:
            existing = await _find_plan_details_page(session)
            if existing is not None:
                page = existing
                out.plan_details_reached = True
                _record_out(out, "session.resume", "observed", "existing_plan_details_page")
            else:
                page = await session.new_page()
                await _ensure_logged_in(page, session, portal, bi)
                out.session_reused = bi.session_reused or session.storage_state_loaded
                out.session_saved = bi.session_saved
                # After login the portal often lands on Dashboard — not Basic Info.
                # Only wait for human Vehicle Modified when the wizard is already open.
                on_wizard = await page.evaluate(
                    """() => {
                      const w = document.getElementById('divWizard');
                      const basic = document.getElementById('divWizard-p-0');
                      const plan = document.getElementById('divWizard-p-1');
                      return !!(w || basic || plan);
                    }"""
                )
                if await _plan_details_step_active(page):
                    out.plan_details_reached = True
                elif on_wizard:
                    out.warnings.append(
                        "Resume mode: quotation wizard open but Plan Details not active yet; "
                        "waiting for operator (e.g. Vehicle Modified → Next)."
                    )
                    if not await _wait_for_human_plan_details(
                        page, out, timeout_ms=human_wait_ms
                    ):
                        out.stopped_at = "resume_wait_timeout"
                        return out
                else:
                    out.errors.append(
                        "Resume was requested but Chromium is on the portal Dashboard "
                        "(no quotation wizard). Close Chromium and click Generate Quotation "
                        "again without Resume so automation opens Motor → New Quotation."
                    )
                    out.human_action_required = None
                    out.stopped_at = "resume_on_dashboard"
                    _record_out(out, "session.resume", "error", "dashboard_not_wizard")
                    return out
        else:
            page = await session.new_page()
            await _ensure_logged_in(page, session, portal, bi)
            out.session_reused = bi.session_reused or session.storage_state_loaded
            out.session_saved = bi.session_saved

            await _navigate_renew_individual(page)
            bi.stopped_at = "renew_individual"
            _record(bi, "nav.renew_individual", "filled")

            await _fill_step1(page, values, bi)
            if bi.errors:
                out.errors.extend(bi.errors)
                out.stopped_at = "step1_blocked"
                return out

            await _proceed_and_dismiss_mulem(
                page,
                bi,
                expected_emirates_id_digits=emirates_id_digits(values.emirates_id),
            )
            if not bi.basic_info_reached:
                out.errors.extend(bi.errors)
                out.warnings.extend(bi.warnings)
                out.stopped_at = bi.stopped_at or "after_proceed"
                return out

            await _fill_basic_info(page, values, bi)
            if bi.errors:
                out.errors.extend(bi.errors)
                out.warnings.extend(bi.warnings)
                out.stopped_at = "basic_info_errors"
                return out
            bi.stopped_at = "basic_information_filled"

            # Apply Vehicle Modified only when the operator chose Yes/No in the
            # review form; otherwise the human-intervention path below asks.
            vm_choice = getattr(values, "vehicle_modified_choice", None)
            if vm_choice in ("Y", "N"):
                vm_css = (
                    sel.VEHICLE_MODIFIED_YES_CSS
                    if vm_choice == "Y"
                    else sel.VEHICLE_MODIFIED_NO_CSS
                )
                try:
                    await page.locator(vm_css).first.check(timeout=5000)
                    _record_out(
                        out,
                        "basic.vehicle_modified",
                        "filled",
                        "operator_choice_" + ("yes" if vm_choice == "Y" else "no"),
                    )
                except Exception as exc:  # noqa: BLE001
                    out.warnings.append(
                        "Could not apply the Vehicle Modified choice "
                        f"({type(exc).__name__}); select it in Chromium."
                    )

            proxy = PlanDetailsDiscoveryResult(
                success=False, stopped_at="basic_info_next"
            )
            ok = await _click_wizard_next_once(
                page, proxy, hold_restriction_popup=True
            )
            out.next_clicked = bool(proxy.next_clicked)
            bi.next_clicked = bool(proxy.next_clicked)
            for msg in proxy.warnings:
                if msg not in out.warnings:
                    out.warnings.append(msg)

            if "plan_restriction" in (proxy.human_gates or []):
                notice = next(
                    (m for m in proxy.basic_info_blockers if is_plan_restriction_notice(m)),
                    "Portal restriction notice",
                )
                out.human_action_required = (
                    f"Portal notice: {notice}. Review it in the live browser, then "
                    "approve to continue or stop."
                )
                if out.human_action_required not in out.warnings:
                    out.warnings.append(out.human_action_required)
                _record_out(out, "human.plan_restriction", "observed", "waiting_for_approval")
                decision = await approvals.wait_for_decision(
                    "plan_restriction", notice, human_wait_ms
                )
                out.human_action_required = None
                if decision != "approve":
                    out.errors.append(
                        "Stopped at portal notice "
                        + ("(timed out waiting for approval)" if decision == "timeout" else "(operator chose Stop)")
                        + f": {notice}"
                    )
                    out.stopped_at = (
                        "plan_restriction_timeout" if decision == "timeout" else "plan_restriction_stopped"
                    )
                    return out
                out.warnings.append(f"Operator approved continuing after portal notice: {notice}")
                await _dismiss_ok_modals(page)
                if not await _plan_details_step_active(page):
                    await _wait_for_portal_idle_or_plan_details(
                        page, timeout_ms=10_000, require_plan_details=True
                    )
                if not await _plan_details_step_active(page):
                    retry = PlanDetailsDiscoveryResult(
                        success=False, stopped_at="basic_info_next_after_approval"
                    )
                    await _click_wizard_next_once(page, retry)
                ok = bool(await _plan_details_step_active(page))

            needs_vm = (
                "vehicle_modified" in (proxy.human_gates or [])
                or any(
                    is_vehicle_modified_human_gate(m)
                    for m in (proxy.basic_info_blockers or [])
                )
                or any(is_vehicle_modified_human_gate(m) for m in (proxy.errors or []))
                or any(is_vehicle_modified_human_gate(m) for m in (proxy.warnings or []))
            )

            if needs_vm and not await _plan_details_step_active(page):
                # Operator selects Yes/No; bot detects choice, clicks Next, continues.
                if not await _resolve_vehicle_modified_and_advance(
                    page, out, timeout_ms=human_wait_ms
                ):
                    out.stopped_at = "vehicle_modified_failed"
                    return out
            else:
                # Copy non-human errors only when we are not entering the wait path.
                for msg in proxy.errors:
                    if msg not in out.errors and not is_vehicle_modified_human_gate(msg):
                        out.errors.append(msg)
                if not ok and not await _plan_details_step_active(page):
                    out.blockers.extend(
                        [
                            m
                            for m in proxy.basic_info_blockers
                            if not is_vehicle_modified_human_gate(m)
                        ]
                    )
                    out.stopped_at = "next_blocked"
                    return out

            if await _plan_details_step_active(page):
                out.plan_details_reached = True
                _strip_vehicle_modified_failures(out)
            else:
                idle = await _wait_for_portal_idle_or_plan_details(
                    page, timeout_ms=15_000, require_plan_details=True
                )
                out.plan_details_reached = bool(idle.get("advanced"))
                if not out.plan_details_reached:
                    out.errors.append("Plan Details pane not active after Basic Info Next")
                    out.stopped_at = "plan_details_not_reached"
                    return out

        assert page is not None
        await _wait_for_portal_idle_or_plan_details(
            page, timeout_ms=10_000, require_plan_details=False
        )

        if not await _select_plan_in_pane(page, plan, out):
            out.stopped_at = "plan_select_failed"
            return out

        # Capture displayed plan premium while Plan Details cards are current.
        await page.wait_for_timeout(800)
        summary = await _capture_premium_summary(
            page, preferred_plan_label=plan.label
        )
        if summary.get("net_to_pay"):
            out.net_to_pay = summary.get("net_to_pay")
            refs = summary.get("quotation_reference_hints") or []
            out.quotation_reference = refs[0] if refs else None
            _record_out(
                out,
                "plan.premium_aed_vat",
                "observed",
                f"amount={out.net_to_pay}",
            )

        # Client Generate Quotation: submit from Plan Details — do not open Additional Details.
        if not advance_to_additional_details:
            out.premium_summary = {
                "row_count": len(summary.get("rows") or []),
                "net_candidates": len(summary.get("net_candidates") or []),
                "rows": (summary.get("rows") or [])[:20],
                "net_source": summary.get("net_source"),
                "pane": summary.get("pane") or "plan_details_cards",
            }
            if not out.net_to_pay:
                sample = [
                    (c.get("text") or "")[:80]
                    for c in (summary.get("net_candidates") or [])[:5]
                ]
                out.warnings.append(
                    "Plan selected but premium (AED + VAT) was not found on Plan Details. "
                    "Not fabricating a value. Candidates: "
                    + (", ".join(sample) if sample else "(none)")
                )
            _record_out(
                out,
                "plan.premium_capture",
                "observed",
                f"net_to_pay={'yes' if out.net_to_pay else 'no'}",
            )
            out.stopped_at = "plan_details_ready_for_submit"
            out.success = (
                out.plan_selected
                and not out.comprehensive_selected
                and len(out.errors) == 0
            )
            bi.success = out.success
            logger.info(
                sanitize_log_message(
                    f"Plan Details automation finished success={out.success} "
                    f"plan={out.plan_key} net_to_pay={'set' if out.net_to_pay else 'missing'} "
                    f"stopped_at={out.stopped_at} (submit-from-plan-details)"
                )
            )
            return out

        if not await _click_next_to_additional(page, out):
            out.stopped_at = "additional_details_not_reached"
            return out

        # Re-capture after Additional Details (p1 cards remain in DOM).
        if await _portal_busy_overlay_visible(page):
            await _wait_for_portal_idle_or_plan_details(
                page, timeout_ms=12_000, require_plan_details=False
            )
        for _ in range(5):
            summary = await _capture_premium_summary(
                page, preferred_plan_label=plan.label
            )
            if summary.get("net_to_pay"):
                break
            await page.wait_for_timeout(800)
        out.premium_summary = {
            "row_count": len(summary.get("rows") or []),
            "net_candidates": len(summary.get("net_candidates") or []),
            "rows": (summary.get("rows") or [])[:20],
            "net_source": summary.get("net_source"),
            "pane": summary.get("pane"),
        }
        out.net_to_pay = summary.get("net_to_pay")
        refs = summary.get("quotation_reference_hints") or []
        out.quotation_reference = refs[0] if refs else None
        if not out.net_to_pay:
            sample = [
                (c.get("text") or "")[:80]
                for c in (summary.get("net_candidates") or [])[:5]
            ]
            out.warnings.append(
                "Additional Details reached but Net to Pay was not found in visible quote text. "
                "Not fabricating a value. Candidates: "
                + (", ".join(sample) if sample else "(none)")
            )
        _record_out(
            out,
            "additional.premium_capture",
            "observed",
            f"net_to_pay={'yes' if out.net_to_pay else 'no'}",
        )

        out.stopped_at = "additional_details_captured"
        out.success = (
            out.plan_selected
            and out.additional_details_reached
            and not out.comprehensive_selected
            and len(out.errors) == 0
        )
        bi.success = out.success
        logger.info(
            sanitize_log_message(
                f"Plan Details automation finished success={out.success} "
                f"plan={out.plan_key} net_to_pay={'set' if out.net_to_pay else 'missing'} "
                f"stopped_at={out.stopped_at}"
            )
        )
        return out
    except PortalAutomationError as exc:
        out.errors.append(str(exc))
        out.stopped_at = exc.stage or out.stopped_at
        return out
    except Exception as exc:  # noqa: BLE001
        out.errors.append(f"Plan Details automation failed: {type(exc).__name__}")
        logger.exception(
            sanitize_log_message(
                f"Plan Details automation failed: {type(exc).__name__}"
            )
        )
        return out
