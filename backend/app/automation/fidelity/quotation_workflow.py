"""
Fidelity United Generate Quotation workflow.

Client flow: Basic Info → Plan Details (select TPL) → Submit Quotation on the
same Plan Details page → Summary → Print Documents → PDF.
Does not open Additional Details or click Previous.

Never pays, issues policies, or fabricates premium/reference values.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.automation.browser.errors import PortalAutomationError
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession
from app.automation.fidelity import selectors as sel
from app.automation.fidelity.case_prep import FidelityBasicInfoCaseValues
from app.automation.fidelity.credentials import FidelityPortalSettings
from app.automation.fidelity.plan_catalog import DEFAULT_FIDELITY_PLAN_KEY
from app.automation.fidelity.basic_info_test import (
    _modal_or_error_visible,
    _pause_then_dismiss_ok,
    _read_swal_message,
)
from app.automation.fidelity.plan_catalog import resolve_plan_option
from app.automation.fidelity.plan_details_automation import (
    PlanDetailsAutomationResult,
    _record_out,
    run_plan_details_automation,
)
from app.automation.fidelity.plan_details_discovery import (
    _plan_details_step_active,
)

logger = logging.getLogger(__name__)

_FORBIDDEN_RE = re.compile(
    r"\bpay\b|payment|issue\s*policy|bind\s*policy|confirm\s*pay",
    re.I,
)


@dataclass
class QuotationWorkflowResult:
    success: bool
    stopped_at: str
    stage: str = "start"
    progress: list[str] = field(default_factory=list)
    playwright_launched: bool = True
    session_reused: bool = False
    session_saved: bool = False
    resumed: bool = False
    plan_key: str = DEFAULT_FIDELITY_PLAN_KEY
    plan_label: str = sel.PLAN_TPL_LABEL
    plan_selected: bool = False
    additional_details_reached: bool = False
    returned_to_plan_details: bool = False
    net_to_pay: str | None = None
    premium_summary: dict[str, Any] = field(default_factory=dict)
    quotation_reference: str | None = None
    quotation_status: str | None = None
    summary_captured: bool = False
    submit_clicked: bool = False
    print_clicked: bool = False
    payment_clicked: bool = False
    awaiting_submit_approval: bool = False
    pdf_relative_path: str | None = None
    print_doc_labels_found: list[str] = field(default_factory=list)
    print_doc_labels_selected: list[str] = field(default_factory=list)
    # Buy → VCC only (None / [] for Renewal): "quotation" | "referred" | "unknown".
    outcome: str | None = None
    referral_reasons: list[str] = field(default_factory=list)
    human_action_required: str | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    field_results: list[Any] = field(default_factory=list)
    portal_url: str | None = None
    finished_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_sanitized_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "stopped_at": self.stopped_at,
            "stage": self.stage,
            "progress": list(self.progress),
            "playwright_launched": self.playwright_launched,
            "session_reused": self.session_reused,
            "session_saved": self.session_saved,
            "resumed": self.resumed,
            "plan_key": self.plan_key,
            "plan_label": self.plan_label,
            "plan_selected": self.plan_selected,
            "additional_details_reached": self.additional_details_reached,
            "returned_to_plan_details": self.returned_to_plan_details,
            "net_to_pay": self.net_to_pay,
            "premium_summary": {
                "row_count": (self.premium_summary or {}).get("row_count"),
                "net_to_pay": self.net_to_pay,
            },
            "quotation_reference": self.quotation_reference,
            "quotation_status": self.quotation_status,
            "summary_captured": self.summary_captured,
            "submit_clicked": bool(self.submit_clicked),
            "print_clicked": bool(self.print_clicked),
            "payment_clicked": False,
            "awaiting_submit_approval": self.awaiting_submit_approval,
            "pdf_relative_path": self.pdf_relative_path,
            "print_doc_labels_found": list(self.print_doc_labels_found)[:20],
            "print_doc_labels_selected": list(self.print_doc_labels_selected)[:10],
            "outcome": self.outcome,
            "referral_reasons": list(self.referral_reasons)[:10],
            "human_action_required": self.human_action_required,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "blockers": list(self.blockers),
            "field_results": [
                {
                    "field_id": getattr(f, "field_id", ""),
                    "status": getattr(f, "status", ""),
                    "detail": getattr(f, "detail", None),
                }
                for f in self.field_results
            ],
            "portal_url": self.portal_url,
            "finished_at": self.finished_at,
        }


def _progress(out: QuotationWorkflowResult, stage: str, note: str | None = None) -> None:
    out.stage = stage
    label = stage if not note else f"{stage}:{note}"
    if label not in out.progress:
        out.progress.append(label)


def _is_exact_submit_quotation_label(label: str) -> bool:
    """Accept only 'Submit Quotation' — dumps also contain bare 'Submit'."""
    return bool(re.search(sel.SUBMIT_QUOTATION_RE, (label or "").strip(), re.I))


async def _inspect_submit_quotation_candidates(page: Any) -> list[dict[str, Any]]:
    """Return Submit Quotation candidate descriptors from the live DOM (no click)."""
    return await page.evaluate(
        """() => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const visible = (el) => {
            if (!el) return false;
            const s = window.getComputedStyle(el);
            if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) {
              return false;
            }
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          };
          const out = [];
          const nodes = Array.from(document.querySelectorAll(
            'a, button, input[type=button], input[type=submit], [role=button], span'
          ));
          for (const el of nodes) {
            const text = norm(el.innerText || el.textContent || el.value || '');
            const aria = norm(el.getAttribute('aria-label') || el.title || '');
            const matched = /^submit\\s+quotation$/i.test(text) || /^submit\\s+quotation$/i.test(aria);
            if (!matched) continue;
            // Prefer clickable ancestor when text is on an inner span/icon.
            let clickable = el;
            if (el.tagName === 'SPAN') {
              clickable = el.closest('a, button, [role=button]') || el;
            }
            const s = window.getComputedStyle(clickable);
            out.push({
              tag: clickable.tagName,
              id: clickable.id || null,
              name: clickable.getAttribute('name'),
              href: clickable.getAttribute('href'),
              className: (clickable.className || '').toString().slice(0, 160),
              text: norm(clickable.innerText || clickable.value || text).slice(0, 80),
              disabled: !!(clickable.disabled || clickable.getAttribute('aria-disabled') === 'true'
                || /\\bdisabled\\b/i.test(clickable.className || '')),
              visible: visible(clickable),
              display: s.display,
              pointerEvents: s.pointerEvents,
            });
            if (out.length >= 10) break;
          }
          return out;
        }"""
    )


async def _find_submit_quotation(page: Any) -> Any | None:
    """
    Locate Submit Quotation using live-verified #submitquotbtn, then label text.

    Never match bare 'Submit'. Prefer visible controls (0×0 while on Additional Details).
    """
    by_id = page.locator(sel.SUBMIT_QUOTATION_ID)
    if await by_id.count():
        try:
            box = await by_id.first.bounding_box()
            if box and box.get("width", 0) > 0 and box.get("height", 0) > 0:
                return by_id.first
        except Exception:  # noqa: BLE001
            return by_id.first

    # Prefer Playwright accessible name / exact text on links & buttons.
    for role in ("link", "button"):
        loc = page.get_by_role(role, name=re.compile(sel.SUBMIT_QUOTATION_RE, re.I))
        if await loc.count():
            return loc.first

    loc = page.locator("a,button,input[type=button],input[type=submit]").filter(
        has_text=re.compile(sel.SUBMIT_QUOTATION_RE, re.I)
    )
    if await loc.count():
        # Prefer an exact-label match among filtered nodes
        for i in range(min(await loc.count(), 12)):
            node = loc.nth(i)
            try:
                text = ((await node.inner_text()) or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            if _is_exact_submit_quotation_label(text):
                return node

    # Last resort: resolve via DOM inspection handle
    candidates = await _inspect_submit_quotation_candidates(page)
    for c in candidates:
        if c.get("disabled"):
            continue
        if not c.get("visible"):
            continue
        if c.get("id"):
            handle = page.locator(f"#{c['id']}").first
            if await handle.count():
                return handle
        if c.get("tag") == "A":
            handle = page.locator("a").filter(
                has_text=re.compile(sel.SUBMIT_QUOTATION_RE, re.I)
            ).first
            if await handle.count():
                return handle
    return None


async def _summary_step_active(page: Any) -> bool:
    try:
        return bool(
            await page.evaluate(
                """() => {
                  const p3 = document.getElementById('divWizard-p-3');
                  if (!p3) return false;
                  const s = window.getComputedStyle(p3);
                  const shown = s.display !== 'none' && s.visibility !== 'hidden';
                  const current = /\\bcurrent\\b/i.test(p3.className || '');
                  return shown && (current || s.display === 'block');
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def _capture_summary(page: Any) -> dict[str, Any]:
    """Capture quotation reference / premium / status from Summary or submission view."""
    return await page.evaluate(
        """() => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const roots = [
            document.getElementById('divWizard-p-3'),
            document.body,
          ].filter(Boolean);
          const texts = [];
          for (const root of roots) {
            for (const el of Array.from(root.querySelectorAll(
              'label,span,td,th,div,p,strong,h1,h2,h3,li,a'
            )).slice(0, 500)) {
              const t = norm(el.innerText || '');
              if (t && t.length < 180) texts.push(t);
              if (texts.length >= 250) break;
            }
          }
          let reference = null;
          let premium = null;
          let status = null;
          const body = norm(document.body && document.body.innerText).slice(0, 8000);
          // Fidelity quotation numbers look like Q/15/400/26/703474 (observed on listing/summary).
          const refBody = body.match(/\\bQ\\/\\d{1,3}\\/\\d{1,4}\\/\\d{1,3}\\/\\d{4,}\\b/);
          if (refBody) reference = refBody[0];
          for (const t of texts) {
            if (!reference) {
              const m = t.match(/\\bQ\\/\\d{1,3}\\/\\d{1,4}\\/\\d{1,3}\\/\\d{4,}\\b/);
              if (m) reference = m[0];
            }
            if (!reference && /quote|reference|quotation\\s*(no|number|#)/i.test(t)) {
              const m = t.match(/([A-Z0-9][-A-Z0-9/]{5,}|\\d{6,})/i);
              if (m) reference = m[1];
            }
            if (!premium && /premium|net\\s*to\\s*pay|amount\\s*payable|amount\\s*to\\s*pay/i.test(t)) {
              const m = t.match(/(?:AED\\s*)?([0-9]{1,3}(?:,[0-9]{3})*(?:\\.[0-9]+)?|[0-9]+\\.[0-9]{2})/);
              if (m) premium = m[1];
            }
            if (!status && /(?:status|referred|quoted|submitted|pending|approved)/i.test(t)
                && t.length < 100) {
              status = t.slice(0, 80);
            }
          }
          if (!status && /your\\s+submission\\s+details\\s+are\\s+as\\s+below/i.test(body)) {
            status = 'Submission details displayed';
          }
          return { reference, premium, status, sample: texts.slice(0, 40) };
        }"""
    )


_CHECKBOX_INSPECT_JS = """() => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const roots = [];
  const pushRoot = (node) => { if (node) roots.push(node); };
  pushRoot(document);
  for (const sel of [
    '.modal.show', '.modal.in', '.modal[style*=\"display: block\"]',
    '[role=dialog]', '.swal2-popup', '.ui-dialog', '#printModal',
    '.print-modal', '.PrintModal', '.modal-dialog'
  ]) {
    document.querySelectorAll(sel).forEach(pushRoot);
  }
  const seen = new Set();
  const out = [];
  for (const root of roots) {
    const boxes = Array.from(root.querySelectorAll(
      'input[type=checkbox], [role=checkbox]'
    ));
    for (const el of boxes) {
      if (seen.has(el)) continue;
      seen.add(el);
      const s = window.getComputedStyle(el);
      // Allow dialog checkboxes that were hidden before Print Documents opened.
      if (s.display === 'none' || s.visibility === 'hidden') continue;
      let label = '';
      if (el.id) {
        const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lab) label = norm(lab.innerText);
      }
      if (!label) {
        const lab = el.closest('label');
        if (lab) label = norm(lab.innerText);
      }
      if (!label && el.parentElement) {
        label = norm(el.parentElement.innerText).slice(0, 120);
      }
      // Trim noisy multi-line blobs to first meaningful line
      if (label.includes('\\n')) {
        label = norm(label.split('\\n').find(Boolean) || label);
      }
      out.push({
        id: el.id || null,
        name: el.name || null,
        checked: !!el.checked,
        label: label.slice(0, 120),
      });
      if (out.length >= 40) return out;
    }
  }
  return out;
}"""


async def _inspect_print_checkboxes(page: Any) -> list[dict[str, Any]]:
    """Collect visible checkboxes on the page and in child frames (print dialog)."""
    boxes: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    async def _collect(target: Any) -> None:
        try:
            rows = await target.evaluate(_CHECKBOX_INSPECT_JS)
        except Exception:  # noqa: BLE001
            return
        for row in rows or []:
            key = f"{row.get('id')}|{row.get('name')}|{row.get('label')}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            boxes.append(row)

    await _collect(page)
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        await _collect(frame)
    return boxes


def _label_matches_verified_print_doc(label: str) -> bool:
    text = (label or "").strip()
    if not text:
        return False
    # Never treat the Print Documents *button* label as a checkbox match.
    if re.search(r"print\s+documents", text, re.I):
        return False
    for pattern in sel.PRINT_DOC_LABEL_RES:
        if re.search(pattern, text, re.I):
            return True
    return False


def _box_is_print_dialog_control(box: dict[str, Any]) -> bool:
    """
    Live Print Documents dialog (b9b1 inspect): Select All Document + terms,
    or labeled Document / Motor Quotation rows when present.
    """
    bid = (box.get("id") or "").strip()
    if bid == sel.PRINT_SELECT_ALL_DOCUMENT_ID:
        return True
    if bid in sel.PRINT_TERMS_IDS:
        return True
    return _label_matches_verified_print_doc(box.get("label") or "")


def _preferred_print_checkboxes(matched: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Live order: Select All Document first (covers Document + Motor Quotation),
    then any labeled doc rows, then terms acceptance boxes.
    """
    select_all: list[dict[str, Any]] = []
    motor: list[dict[str, Any]] = []
    document: list[dict[str, Any]] = []
    terms: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for box in matched:
        bid = (box.get("id") or "").strip()
        lab = (box.get("label") or "").strip().lower()
        if bid == sel.PRINT_SELECT_ALL_DOCUMENT_ID:
            select_all.append(box)
        elif bid in sel.PRINT_TERMS_IDS or re.search(
            r"agree|terms\s+and\s+conditions", lab, re.I
        ):
            terms.append(box)
        elif re.search(r"motor\s*quotation", lab, re.I):
            motor.append(box)
        elif re.search(r"^\s*documents?\s*$", lab, re.I):
            document.append(box)
        else:
            other.append(box)
    ordered = select_all + motor + document + other + terms
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for box in ordered:
        key = f"{box.get('id')}|{box.get('label')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(box)
    return out


def _is_forbidden_summary_control(text: str, control_id: str | None = None) -> bool:
    if control_id and control_id in sel.FORBIDDEN_SUMMARY_CONTROL_IDS:
        return True
    blob = text or ""
    return any(re.search(pat, blob, re.I) for pat in sel.FORBIDDEN_SUMMARY_CONTROL_RES)


async def _locate_print_documents_control(page: Any) -> Any | None:
    """Find Summary-page Print Documents (never Pay / Referral)."""
    candidates = [
        page.locator(sel.PRINT_DOCUMENTS_CSS_HINT).filter(
            has_text=re.compile(sel.PRINT_DOCUMENTS_RE, re.I)
        ),
        page.get_by_role("link", name=re.compile(sel.PRINT_DOCUMENTS_RE, re.I)),
        page.get_by_role("button", name=re.compile(sel.PRINT_DOCUMENTS_RE, re.I)),
        page.locator("a,button,span.btn-LeftIcon").filter(
            has_text=re.compile(sel.PRINT_DOCUMENTS_RE, re.I)
        ),
    ]
    for loc in candidates:
        try:
            if await loc.count() == 0:
                continue
            first = loc.first
            try:
                label = ((await first.inner_text()) or "").strip()
                cid = await first.get_attribute("id")
            except Exception:  # noqa: BLE001
                label, cid = "", None
            if _is_forbidden_summary_control(label, cid):
                continue
            return first
        except Exception:  # noqa: BLE001
            continue
    return None


async def _locate_print_section_button(page: Any) -> Any | None:
    """Locate Print Section inside the Print Documents dialog (client-confirmed)."""
    section_re = re.compile(sel.PRINT_SECTION_BUTTON_RE, re.I)
    fallback_re = re.compile(sel.PRINT_POPUP_BUTTON_RE, re.I)
    scopes: list[Any] = [page]
    try:
        scopes.extend([f for f in page.frames if f != page.main_frame])
    except Exception:  # noqa: BLE001
        pass

    async def _from_scope(scope: Any, pattern: re.Pattern[str]) -> Any | None:
        for factory in (
            lambda: scope.get_by_role("button", name=pattern),
            lambda: scope.get_by_role("link", name=pattern),
            lambda: scope.locator(
                "button, a, input[type=button], input[type=submit]"
            ).filter(has_text=pattern),
        ):
            try:
                loc = factory()
                if await loc.count() == 0:
                    continue
                first = loc.first
                try:
                    label = ((await first.inner_text()) or "").strip()
                    if not label:
                        label = (
                            (await first.get_attribute("value")) or ""
                        ).strip()
                    cid = await first.get_attribute("id")
                except Exception:  # noqa: BLE001
                    label, cid = "Print Section", None
                if _is_forbidden_summary_control(label, cid) or _FORBIDDEN_RE.search(
                    label
                ):
                    continue
                # Prefer Print Section; skip bare unrelated Print if Section exists later
                return first
            except Exception:  # noqa: BLE001
                continue
        return None

    for scope in scopes:
        hit = await _from_scope(scope, section_re)
        if hit is not None:
            return hit
    for scope in scopes:
        hit = await _from_scope(scope, fallback_re)
        if hit is not None:
            return hit
    return None


async def _check_print_checkbox(page: Any, box: dict[str, Any]) -> bool:
    """Check one Print Documents dialog checkbox by id, then label text."""
    label = (box.get("label") or "").strip()
    box_id = box.get("id")
    targets: list[Any] = [page]
    try:
        targets.extend([f for f in page.frames if f != page.main_frame])
    except Exception:  # noqa: BLE001
        pass

    for scope in targets:
        if box_id:
            loc = scope.locator(f"#{box_id}").first
            try:
                if await loc.count() == 0:
                    pass
                else:
                    if not await loc.is_checked():
                        await loc.check(force=True, timeout=5000)
                    return True
            except Exception:  # noqa: BLE001
                try:
                    await loc.click(force=True, timeout=5000)
                    return True
                except Exception:  # noqa: BLE001
                    pass
        if label:
            try:
                # Click the label text near the checkbox (dialog body)
                lab = scope.get_by_text(label, exact=True).first
                if await lab.count() > 0:
                    await lab.click(timeout=5000)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


async def _ensure_motor_quotation_row_checked(page: Any) -> bool:
    """
    Live Print Document modal: table row \"Motor Quotation\" with a checkbox.
    Must be checked before Print or portal shows \"No Document Selected\".
    """
    checked = await page.evaluate(
        """() => {
          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
          const isVisible = (el) => {
            if (!el) return false;
            const s = window.getComputedStyle(el);
            if (s.display === 'none' || s.visibility === 'hidden') return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          };
          // Prefer the Print Document modal only (avoid summary-page terms).
          let roots = Array.from(document.querySelectorAll(
            '.modal.show, .modal.in, .modal[style*=\"display: block\"], [role=dialog], .ui-dialog'
          )).filter(isVisible);
          // Modal titled Print Document
          roots = roots.filter((root) =>
            /print\\s*document/i.test(norm(root.innerText || '').slice(0, 200))
            || root.querySelector('table')
          );
          if (!roots.length) {
            // Last resort: any visible dialog containing Motor Quotation + checkbox
            roots = Array.from(document.querySelectorAll(
              '.modal, [role=dialog], .ui-dialog, .modal-dialog'
            )).filter((el) =>
              isVisible(el) && /motor\\s*quotation/i.test(norm(el.innerText || ''))
            );
          }
          for (const root of roots) {
            const rows = Array.from(root.querySelectorAll('tr'));
            for (const row of rows) {
              const text = norm(row.innerText || '');
              if (!/motor\\s*quotation/i.test(text)) continue;
              const box = row.querySelector('input[type=checkbox]');
              if (!box || !isVisible(box)) continue;
              if (!box.checked) {
                box.click();
                if (!box.checked) {
                  box.checked = true;
                  box.dispatchEvent(new Event('change', { bubbles: true }));
                }
              }
              return { ok: !!box.checked, via: 'table_row' };
            }
            for (const box of root.querySelectorAll('input[type=checkbox]')) {
              if (!isVisible(box)) continue;
              const around = norm(
                (box.closest('tr, label, li, td') || box.parentElement || box)
                  .innerText || ''
              );
              if (!/motor\\s*quotation/i.test(around)) continue;
              if (!box.checked) {
                box.click();
                if (!box.checked) {
                  box.checked = true;
                  box.dispatchEvent(new Event('change', { bubbles: true }));
                }
              }
              return { ok: !!box.checked, via: 'near_text' };
            }
          }
          return { ok: false };
        }"""
    )
    if isinstance(checked, dict) and checked.get("ok"):
        return True

    # Playwright locator fallback: checkbox in a row containing Motor Quotation
    scopes: list[Any] = [page]
    try:
        scopes.extend([f for f in page.frames if f != page.main_frame])
    except Exception:  # noqa: BLE001
        pass
    for scope in scopes:
        try:
            row = scope.locator("tr, label, li").filter(
                has_text=re.compile(r"motor\s*quotation", re.I)
            ).first
            if await row.count() == 0:
                continue
            box = row.locator("input[type=checkbox]").first
            if await box.count() == 0:
                continue
            if not await box.is_checked():
                await box.check(force=True, timeout=5000)
            return True
        except Exception:  # noqa: BLE001
            try:
                await box.click(force=True, timeout=5000)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


async def _dismiss_no_document_selected(page: Any) -> bool:
    """Dismiss portal alert: No Document Selected / select any document to print."""
    try:
        if not await _modal_or_error_visible(page):
            return False
        msg = (await _read_swal_message(page) or "").lower()
        if "no document selected" in msg or "select any document" in msg:
            await _pause_then_dismiss_ok(page, pause_ms=400)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def _click_print_and_save_pdf(
    page: Any,
    out: QuotationWorkflowResult,
    *,
    pdf_dir: Path,
    job_id: str,
) -> bool:
    """
    Summary → Print Documents → check Document + Motor Quotation → Print Section.

    PDF bytes are stored under the job quotations folder so the UI can open a
    native Save As dialog (operator chooses filename + personal directory).
    """
    # Client: scroll Summary until Print Documents is reachable
    try:
        await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    except Exception:  # noqa: BLE001
        pass
    await page.wait_for_timeout(400)

    print_btn = await _locate_print_documents_control(page)
    if print_btn is None:
        # One more scroll attempt mid-page then re-locate
        try:
            await page.mouse.wheel(0, 1200)
            await page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            pass
        print_btn = await _locate_print_documents_control(page)
    if print_btn is None:
        out.errors.append("Print Documents control not found on Summary")
        _record_out(out, "print.documents", "error", "control_missing")
        return False

    try:
        label = ((await print_btn.inner_text()) or "").strip()
        cid = await print_btn.get_attribute("id")
    except Exception:  # noqa: BLE001
        label, cid = "Print Documents", None

    try:
        await print_btn.scroll_into_view_if_needed()
        await print_btn.click(timeout=10000)
    except Exception as exc:  # noqa: BLE001
        out.errors.append(f"Print Documents click failed: {type(exc).__name__}")
        return False

    # Wait for Print Document modal (Motor Quotation row) or known checkboxes
    boxes: list[dict[str, Any]] = []
    motor_row_ready = False
    for _ in range(30):
        await page.wait_for_timeout(400)
        motor_row_ready = await _ensure_motor_quotation_row_checked(page)
        boxes = await _inspect_print_checkboxes(page)
        matched_probe = [b for b in boxes if _box_is_print_dialog_control(b)]
        if motor_row_ready or matched_probe:
            break
        section_probe = await _locate_print_section_button(page)
        if section_probe is not None and (boxes or motor_row_ready):
            break

    out.print_doc_labels_found = [
        b.get("label") or b.get("id") or "" for b in boxes if b.get("label") or b.get("id")
    ]
    if motor_row_ready and "Motor Quotation" not in out.print_doc_labels_found:
        out.print_doc_labels_found.insert(0, "Motor Quotation")

    try:
        pdf_dir.mkdir(parents=True, exist_ok=True)
        dump_path = pdf_dir / "print_documents_inspect.json"
        dump_path.write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "inspected_at": datetime.now(timezone.utc).isoformat(),
                    "checkboxes": boxes,
                    "motor_quotation_row_checked": motor_row_ready,
                    "print_control": {"label": label, "id": cid},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        out.warnings.append(f"Print Documents inspection saved: {dump_path.name}")
    except Exception:  # noqa: BLE001
        out.warnings.append("Could not persist Print Documents inspection dump")

    # Required: Motor Quotation checkbox in the Print Document table
    if not motor_row_ready:
        motor_row_ready = await _ensure_motor_quotation_row_checked(page)
    if motor_row_ready:
        out.print_doc_labels_selected.append("Motor Quotation")
        _record_out(out, "print.motor_quotation", "filled", "row_checkbox_checked")
    else:
        out.errors.append(
            "Print Document modal opened, but the Motor Quotation checkbox could not "
            "be checked. Portal requires it before Print (No Document Selected)."
        )
        _record_out(out, "print.motor_quotation", "error", "checkbox_not_checked")
        return False

    # Optional: select-all / terms if present (do not replace Motor Quotation)
    matched = [b for b in boxes if _box_is_print_dialog_control(b)]
    to_select = _preferred_print_checkboxes(matched)
    for box in to_select:
        lab = (box.get("label") or "").lower()
        if "motor" in lab and "quotation" in lab:
            continue  # already handled via row checkbox
        ok = await _check_print_checkbox(page, box)
        if ok:
            out.print_doc_labels_selected.append(
                box.get("label") or box.get("id") or ""
            )

    popup_print = await _locate_print_section_button(page)
    if popup_print is None:
        out.errors.append(
            "Motor Quotation checked, but Print button was not found in the dialog."
        )
        _record_out(out, "print.popup", "error", "print_button_missing")
        return False

    try:
        popup_label = ((await popup_print.inner_text()) or "").strip()
        if not popup_label:
            popup_label = ((await popup_print.get_attribute("value")) or "").strip()
        popup_id = await popup_print.get_attribute("id")
    except Exception:  # noqa: BLE001
        popup_label, popup_id = "Print", None
    if _is_forbidden_summary_control(popup_label, popup_id) or _FORBIDDEN_RE.search(
        popup_label
    ):
        out.errors.append(f"Refusing forbidden print control: {popup_label[:40]}")
        return False

    # Re-confirm Motor Quotation right before Print (portal validates on click)
    await _ensure_motor_quotation_row_checked(page)

    pdf_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ref_slug = re.sub(r"[^\w]+", "_", (out.quotation_reference or "quote"))[:40]
    target = pdf_dir / f"motor_quotation_{job_id[:8]}_{ref_slug}_{stamp}.pdf"

    saved = False
    try:
        async with page.expect_download(timeout=60_000) as download_info:
            await popup_print.scroll_into_view_if_needed()
            await popup_print.click(timeout=10000)
        # If portal complained that no document was selected, fix and retry once
        if await _dismiss_no_document_selected(page):
            out.warnings.append(
                "Portal said No Document Selected; re-checking Motor Quotation and retrying Print."
            )
            await _ensure_motor_quotation_row_checked(page)
            async with page.expect_download(timeout=60_000) as download_info2:
                await popup_print.click(timeout=10000)
            download = await download_info2.value
        else:
            download = await download_info.value
        await download.save_as(str(target))
        saved = target.is_file() and target.stat().st_size > 0
        out.print_clicked = True
        _record_out(out, "print.section", "filled", popup_label[:40] or "Print")
    except Exception as download_exc:  # noqa: BLE001
        # Retry path if first click raised because of validation modal
        if await _dismiss_no_document_selected(page):
            out.warnings.append(
                "No Document Selected after Print; re-checking Motor Quotation and retrying."
            )
            await _ensure_motor_quotation_row_checked(page)
            try:
                async with page.expect_download(timeout=60_000) as download_info3:
                    await popup_print.click(timeout=10000)
                download = await download_info3.value
                await download.save_as(str(target))
                saved = target.is_file() and target.stat().st_size > 0
                out.print_clicked = True
                _record_out(out, "print.section", "filled", "retry_after_no_document")
            except Exception as retry_exc:  # noqa: BLE001
                out.warnings.append(
                    f"Download still missing after retry ({type(retry_exc).__name__})"
                )
        if not saved:
            out.warnings.append(
                f"Download event missing after Print ({type(download_exc).__name__}); "
                "trying popup/PDF tab"
            )
        try:
            async with page.expect_popup(timeout=20_000) as popup_info:
                await popup_print.click(timeout=10000)
            popup = await popup_info.value
            await popup.wait_for_load_state("domcontentloaded")
            url = popup.url or ""
            if ".pdf" in url.lower() or "pdf" in url.lower():
                resp = await popup.context.request.get(url)
                if resp.ok:
                    body = await resp.body()
                    if body[:4] == b"%PDF":
                        target.write_bytes(body)
                        saved = True
            out.print_clicked = True
        except Exception as popup_exc:  # noqa: BLE001
            out.warnings.append(f"Popup capture failed ({type(popup_exc).__name__})")
            try:
                await popup_print.click(timeout=10000)
            except Exception:  # noqa: BLE001
                pass
            out.print_clicked = True
            for p in page.context.pages:
                url = (p.url or "").lower()
                if ".pdf" not in url and "application/pdf" not in url:
                    continue
                try:
                    resp = await p.context.request.get(p.url)
                    if resp.ok:
                        body = await resp.body()
                        if body[:4] == b"%PDF":
                            target.write_bytes(body)
                            saved = True
                            break
                except Exception:  # noqa: BLE001
                    continue

    if not saved:
        out.human_action_required = (
            "Print Section was clicked but the PDF was not captured automatically. "
            "If the portal opened a PDF window, use the browser Save / Download there "
            "(choose your own filename and folder). Otherwise retry Print Section."
        )
        out.warnings.append(out.human_action_required)
        out.print_clicked = True
        _record_out(out, "print.pdf", "error", "download_not_captured")
        return False

    out.print_clicked = True
    out.pdf_relative_path = str(target.name)
    out.warnings.append(
        "Quotation PDF captured. Use Save quotation PDF in the app to pick the "
        "filename and personal directory."
    )
    _record_out(out, "print.pdf", "filled", f"bytes_saved={target.stat().st_size}")
    return True


def _merge_plan_result(
    out: QuotationWorkflowResult, plan: PlanDetailsAutomationResult
) -> None:
    out.session_reused = plan.session_reused
    out.session_saved = plan.session_saved
    out.resumed = plan.resumed_from_plan_details
    out.plan_key = plan.plan_key
    out.plan_label = plan.plan_label
    out.plan_selected = plan.plan_selected
    out.additional_details_reached = plan.additional_details_reached
    out.net_to_pay = plan.net_to_pay
    out.premium_summary = dict(plan.premium_summary or {})
    out.quotation_reference = plan.quotation_reference
    out.human_action_required = plan.human_action_required
    out.field_results.extend(plan.field_results)
    for e in plan.errors:
        if e not in out.errors:
            out.errors.append(e)
    for w in plan.warnings:
        if w not in out.warnings:
            out.warnings.append(w)
    for b in plan.blockers:
        if b not in out.blockers:
            out.blockers.append(b)


async def run_generate_quotation(
    *,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    values: FidelityBasicInfoCaseValues,
    job_id: str,
    pdf_dir: Path,
    plan_key: str | None = None,
    coverage_preference: str | None = None,
    resume: bool = False,
    acknowledge_submit_quotation: bool = False,
    human_wait_ms: int = 180_000,
) -> QuotationWorkflowResult:
    """
    Full Generate Quotation path. Submit Quotation only when
    acknowledge_submit_quotation=True (explicit operator approval).
    """
    out = QuotationWorkflowResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
        resumed=bool(resume),
    )
    try:
        plan_opt = resolve_plan_option(plan_key)
        out.plan_key = plan_opt.key
        out.plan_label = plan_opt.label
    except ValueError as exc:
        out.errors.append(str(exc))
        out.stopped_at = "invalid_plan_key"
        out.playwright_launched = False
        return out

    # Stale submit marker without a PDF (e.g. Chromium was closed mid-print) used to
    # open about:blank and attempt a broken print-only retry. Clear it and run the
    # full Generate Quotation path again instead.
    submit_marker_early = pdf_dir / "submit_quotation_done.json"
    existing_pdfs_early = (
        list(pdf_dir.glob("motor_quotation_*.pdf")) if pdf_dir.exists() else []
    )
    if submit_marker_early.is_file() and existing_pdfs_early:
        out.blockers.append(
            "This job already has a submitted quotation and a saved PDF. "
            "Create a new job to generate another quotation."
        )
        out.stopped_at = "duplicate_submit_blocked"
        out.playwright_launched = False
        return out
    if submit_marker_early.is_file() and not existing_pdfs_early:
        try:
            submit_marker_early.unlink()
            out.warnings.append(
                "Cleared incomplete submit marker (no PDF yet). "
                "Running full Generate Quotation again."
            )
        except Exception:  # noqa: BLE001
            out.warnings.append(
                "Could not clear incomplete submit marker; continuing full run."
            )

    _progress(out, "basic_and_plan")
    # Client: stay on Plan Details after TPL select; Submit there (no Additional / Previous).
    plan_result = await run_plan_details_automation(
        session=session,
        portal=portal,
        values=values,
        plan_key=plan_opt.key,
        coverage_preference=coverage_preference,
        resume_from_plan_details=resume,
        human_wait_ms=human_wait_ms,
        advance_to_additional_details=False,
    )
    _merge_plan_result(out, plan_result)

    if plan_result.human_action_required and not plan_result.plan_details_reached:
        out.stopped_at = plan_result.stopped_at
        out.success = False
        return out

    if not plan_result.plan_selected:
        out.stopped_at = plan_result.stopped_at or "plan_select_failed"
        out.success = False
        return out

    # Successful Plan Details path — drop stale Basic Info advance noise if any remained.
    out.errors = [
        e
        for e in out.errors
        if not re.search(r"did not advance to Plan Details|empty fileupload fields", e, re.I)
    ]
    out.blockers = [
        b
        for b in out.blockers
        if not re.search(r"did not advance to Plan Details|empty fileupload fields", b, re.I)
    ]

    # Never left Plan Details — ready to Submit Quotation on this page.
    out.returned_to_plan_details = True
    _progress(out, "plan_details", "ready_for_submit")

    try:
        pages = list(session.context.pages)
        page = pages[-1] if pages else await session.new_page()
    except Exception as exc:  # noqa: BLE001
        out.errors.append(f"No browser page after Plan Details: {type(exc).__name__}")
        out.stopped_at = "page_lost"
        return out

    if not await _plan_details_step_active(page):
        out.errors.append(
            "Expected Plan Details after plan select so Submit Quotation can run; "
            "pane is not active."
        )
        out.stopped_at = "plan_details_not_active_for_submit"
        return out

    # Refresh premium / quote ref on Plan Details before Submit.
    try:
        from app.automation.fidelity.plan_details_automation import (  # noqa: PLC0415
            _capture_premium_summary,
        )

        late = await _capture_premium_summary(
            page, preferred_plan_label=out.plan_label or sel.PLAN_TPL_LABEL
        )
        if late.get("net_to_pay") and not out.net_to_pay:
            out.net_to_pay = late["net_to_pay"]
            out.warnings.append(
                f"Displayed plan premium (AED + VAT) captured on Plan Details: {out.net_to_pay}"
            )
            _record_out(out, "plan.premium_aed_vat", "observed", out.net_to_pay)
        refs = late.get("quotation_reference_hints") or []
        if refs and not out.quotation_reference:
            out.quotation_reference = refs[0]
            _record_out(out, "plan.quote_reference", "observed", out.quotation_reference)
    except Exception:  # noqa: BLE001
        pass

    submit_candidates = await _inspect_submit_quotation_candidates(page)
    submit_ctrl = await _find_submit_quotation(page)
    if submit_ctrl is None:
        detail = "not_found"
        if submit_candidates:
            detail = (
                "found_but_not_clickable:"
                + ",".join(
                    f"{c.get('tag')}:vis={c.get('visible')}:dis={c.get('disabled')}"
                    for c in submit_candidates[:3]
                )
            )
            out.warnings.append(
                "Submit Quotation candidates observed but not clickable: "
                + detail
            )
        else:
            out.warnings.append(
                "Submit Quotation control not found on Plan Details "
                "(Quote Information sidebar after plan select)."
            )
        _record_out(out, "submit.locate", "missing", detail)
    else:
        _record_out(out, "submit.locate", "observed", "submit_quotation_present")

    if not acknowledge_submit_quotation:
        out.awaiting_submit_approval = True
        out.stopped_at = "awaiting_submit_approval"
        out.success = (
            out.plan_selected
            and out.returned_to_plan_details
            and len(out.errors) == 0
        )
        out.warnings.append(
            "Stopped before Submit Quotation on Plan Details. Re-run with submit approval."
        )
        _progress(out, "awaiting_submit_approval")
        return out

    # --- Authorized Submit Quotation (from Plan Details) ---
    submit_marker = pdf_dir / "submit_quotation_done.json"
    existing_pdfs = list(pdf_dir.glob("motor_quotation_*.pdf")) if pdf_dir.exists() else []
    if submit_marker.is_file() and existing_pdfs:
        out.blockers.append(
            "Submit Quotation was already recorded for this job and a PDF exists "
            f"({submit_marker.name}). Refusing duplicate live submit."
        )
        out.stopped_at = "duplicate_submit_blocked"
        return out
    if submit_marker.is_file() and not existing_pdfs:
        try:
            submit_marker.unlink()
            out.warnings.append(
                "Cleared incomplete submit marker before re-submit (PDF was never saved)."
            )
        except Exception:  # noqa: BLE001
            pass

    if submit_ctrl is None:
        # Surface exact candidate state rather than guessing another control.
        if submit_candidates:
            disabled = [c for c in submit_candidates if c.get("disabled") or not c.get("visible")]
            out.errors.append(
                "Cannot submit: Submit Quotation is present but not clickable "
                f"({disabled[:2]}). Resolve portal conditions or complete required fields."
            )
        else:
            out.errors.append("Cannot submit: Submit Quotation control not found")
        out.stopped_at = "submit_control_missing"
        return out

    try:
        await submit_ctrl.scroll_into_view_if_needed()
        await submit_ctrl.click(timeout=15000)
        out.submit_clicked = True
        _record_out(out, "submit.quotation", "filled", "clicked")
        _progress(out, "submit_quotation", "clicked")
        try:
            submit_marker.write_text(
                json.dumps(
                    {
                        "job_id": job_id,
                        "clicked_at": datetime.now(timezone.utc).isoformat(),
                        "net_to_pay": out.net_to_pay,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            out.warnings.append("Could not persist submit marker file")
    except Exception as exc:  # noqa: BLE001
        out.errors.append(f"Submit Quotation click failed: {type(exc).__name__}")
        out.stopped_at = "submit_failed"
        return out

    await page.wait_for_timeout(1500)
    if await _modal_or_error_visible(page):
        msg = await _read_swal_message(page)
        if msg:
            out.warnings.append(f"Modal after Submit: {msg}")
            if re.search(
                r"pay|payment|issue\s*policy|referral|refer\s*back|bind",
                msg or "",
                re.I,
            ):
                out.errors.append(
                    "Portal prompted payment/issue/referral — refusing to continue"
                )
                await _pause_then_dismiss_ok(page)
                out.stopped_at = "payment_or_issue_prompt"
                return out
            await _pause_then_dismiss_ok(page)

    # Wait for Summary
    for _ in range(40):
        if await _summary_step_active(page):
            break
        await page.wait_for_timeout(500)
    if not await _summary_step_active(page):
        out.warnings.append("Summary pane not clearly active after Submit; capturing anyway")
    _progress(out, "summary")

    summary = await _capture_summary(page)
    if summary.get("reference"):
        out.quotation_reference = summary["reference"]
    if summary.get("premium") and not out.net_to_pay:
        out.net_to_pay = summary["premium"]
    out.quotation_status = summary.get("status")
    out.summary_captured = bool(
        out.quotation_reference or out.net_to_pay or out.quotation_status
    )
    _record_out(
        out,
        "summary.capture",
        "observed" if out.summary_captured else "missing",
        f"ref={'yes' if out.quotation_reference else 'no'}",
    )

    _progress(out, "print_documents")
    pdf_ok = await _click_print_and_save_pdf(
        page, out, pdf_dir=pdf_dir, job_id=job_id
    )
    if pdf_ok and out.pdf_relative_path:
        # Caller stores under quotations/{job_id}/ — expose relative from data_dir
        out.pdf_relative_path = f"quotations/{job_id}/{out.pdf_relative_path}"

    out.stopped_at = (
        "quotation_pdf_saved"
        if pdf_ok
        else ("summary_captured" if out.summary_captured else "after_submit")
    )
    out.success = (
        out.submit_clicked
        and out.summary_captured
        and len(out.errors) == 0
        and not out.payment_clicked
    )
    logger.info(
        sanitize_log_message(
            f"Generate Quotation finished success={out.success} "
            f"submit={out.submit_clicked} pdf={bool(out.pdf_relative_path)} "
            f"stopped_at={out.stopped_at}"
        )
    )
    return out
