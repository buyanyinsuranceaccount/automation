"""
One-off Plan Details deep inspection (Phase 4B).

Uses existing discovery helpers to reach Plan Details via one Basic-Info Next.
Then dumps Choose Your Plan / quote / nav controls WITHOUT selecting a plan
or clicking Next / Submit / Print / Pay.

Does not modify application packages — write-only under data/browser/.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.automation.browser.session import (
    BrowserSession,
    BrowserSessionConfig,
    browser_config_from_settings,
)
from app.automation.browser.windows_loop import run_playwright_coroutine
from app.automation.fidelity.case_prep import prepare_basic_info_case_values
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.plan_details_discovery import run_plan_details_discovery
from app.config import get_settings
from app.db import get_engine, reset_engine
from app.models import Job
from app.review_schema import ReviewPayload

DEFAULT_JOB = "89a9a044-20e4-4013-8dd6-b54080b5936f"

# Deep dump only — never click these.
_DEEP_INSPECT_JS = r"""() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const s = window.getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  // Locate Choose Your Plan / quote region by text
  const all = Array.from(document.querySelectorAll('div,section,fieldset,form,table,tr,td,span,h1,h2,h3,h4,label,a,button,input,select'));
  const chooseRoots = all.filter(el => /choose\s*your\s*plan/i.test(norm(el.innerText || '')) && visible(el))
    .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)
    .slice(0, 8);

  const quoteEls = all.filter(el => /your\s*quote\s*\/?\s*reference\s*number/i.test(norm(el.innerText || el.textContent || '')) && visible(el))
    .slice(0, 12);

  const quoteFields = [];
  const quoteCandidates = document.querySelectorAll(
    'input, span, strong, b, label, td, div, h1, h2, h3, h4, p'
  );
  for (const el of quoteCandidates) {
    if (!visible(el)) continue;
    const t = norm(el.innerText || el.textContent || el.value || '');
    if (!/quote|reference/i.test(t) && !/quoteref|quote_ref|polquot|referenceno|ref\s*no/i.test(el.id || el.name || '')) {
      continue;
    }
    quoteFields.push({
      tag: el.tagName,
      id: el.id || null,
      name: el.name || null,
      className: (el.className || '').toString().slice(0, 120),
      text: t.slice(0, 200),
      value: el.value != null ? String(el.value).slice(0, 120) : null,
    });
    if (quoteFields.length >= 25) break;
  }

  // Inputs named like plan / cover / product
  const planInputs = Array.from(document.querySelectorAll('input, select, button, a'))
    .filter(visible)
    .filter(el => {
      const blob = [
        el.id, el.name, el.className, el.getAttribute('onclick'),
        el.getAttribute('data-plan'), el.getAttribute('aria-label'),
        el.value, el.innerText
      ].map(x => (x || '').toString()).join(' ');
      return /plan|cover|comp|tpl|third|product|prem|quot|package|select\s*plan/i.test(blob);
    })
    .slice(0, 80)
    .map(el => {
      let label = '';
      if (el.id) {
        const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lab) label = norm(lab.innerText);
      }
      if (!label) label = norm((el.closest('label') || el.parentElement || {}).innerText || '').slice(0, 160);
      return {
        tag: el.tagName,
        type: el.type || null,
        id: el.id || null,
        name: el.name || null,
        value: el.value != null ? String(el.value).slice(0, 120) : null,
        checked: !!el.checked,
        disabled: !!el.disabled,
        className: (el.className || '').toString().slice(0, 120),
        label: label.slice(0, 160),
        text: norm(el.innerText || '').slice(0, 120),
        href: el.getAttribute && el.getAttribute('href'),
        onclick: (el.getAttribute && (el.getAttribute('onclick') || '')).slice(0, 160) || null,
      };
    });

  // Cards under Choose Your Plan vicinity
  const planCards = [];
  const cardSel = document.querySelectorAll(
    '.card, .panel, [class*="plan"], [class*="Plan"], [class*="cover"], [class*="Cover"], [class*="product"], [class*="Package"], table tr'
  );
  for (const el of cardSel) {
    if (!visible(el)) continue;
    const text = norm(el.innerText).slice(0, 300);
    if (!/comprehensive|third\s*party|tpl|agency|garage|choose\s*your\s*plan|plan|cover|premium|aed|select/i.test(text)) {
      continue;
    }
    const inputs = Array.from(el.querySelectorAll('input, button, a, select')).slice(0, 12).map(inp => ({
      tag: inp.tagName,
      type: inp.type || null,
      id: inp.id || null,
      name: inp.name || null,
      value: inp.value != null ? String(inp.value).slice(0, 80) : null,
      checked: !!inp.checked,
      text: norm(inp.innerText || '').slice(0, 80),
    }));
    planCards.push({
      tag: el.tagName,
      id: el.id || null,
      className: (el.className || '').toString().slice(0, 140),
      text,
      inputs,
    });
    if (planCards.length >= 40) break;
  }

  // Wizard step state
  const wizard = Array.from(document.querySelectorAll(
    '#divWizard li, #divWizard a, .wizard li, .wizard a, [role=tab]'
  )).slice(0, 30).map(el => ({
    text: norm(el.innerText).slice(0, 80),
    id: el.id || null,
    className: (el.className || '').toString().slice(0, 100),
    ariaSelected: el.getAttribute('aria-selected'),
    href: el.getAttribute('href'),
  }));

  // Nav / action controls
  const actions = Array.from(document.querySelectorAll('a, button, input[type=button], input[type=submit]'))
    .filter(visible)
    .map(el => ({
      tag: el.tagName,
      type: el.type || null,
      id: el.id || null,
      name: el.name || null,
      className: (el.className || '').toString().slice(0, 100),
      text: norm(el.innerText || el.value || '').slice(0, 100),
      disabled: !!el.disabled,
      href: el.getAttribute && el.getAttribute('href'),
    }))
    .filter(a => a.text && /^(next|previous|select\s*plan|submit|print|pay|quotation)/i.test(a.text)
      || /next|previous|select\s*plan|submit\s*quotation|print|pay/i.test(a.text))
    .slice(0, 40);

  // Required markers near plan area (red labels / *)
  const requiredHints = Array.from(document.querySelectorAll('label, span, th, td, .required, [class*=\"mandat\"]'))
    .filter(visible)
    .map(el => ({
      text: norm(el.innerText).slice(0, 100),
      className: (el.className || '').toString().slice(0, 80),
      color: window.getComputedStyle(el).color,
      for: el.getAttribute('for'),
    }))
    .filter(x => x.text && (
      /\*/.test(x.text)
      || /required|plan|cover|add-?on|excess|repair|agency/i.test(x.text)
    ))
    .slice(0, 40);

  // Pane visibility: which wizard panel is displayed
  const panes = Array.from(document.querySelectorAll(
    '#divWizard-p-0, #divWizard-p-1, #divWizard-p-2, #divWizard-p-3, .content, [id*=\"Wizard-p\"]'
  )).map(el => ({
    id: el.id || null,
    className: (el.className || '').toString().slice(0, 120),
    display: window.getComputedStyle(el).display,
    visibility: window.getComputedStyle(el).visibility,
    textHead: norm(el.innerText).slice(0, 200),
  })).slice(0, 10);

  // Body snippets around Choose Your Plan
  let bodySnippet = '';
  const idx = (document.body.innerText || '').search(/choose\s*your\s*plan/i);
  if (idx >= 0) {
    bodySnippet = norm((document.body.innerText || '').slice(Math.max(0, idx - 80), idx + 800));
  }

  return {
    title: (document.title || '').slice(0, 120),
    urlPath: (location.pathname || '') + (location.hash || ''),
    chooseYourPlanRootCount: chooseRoots.length,
    chooseYourPlanRoots: chooseRoots.map(el => ({
      tag: el.tagName,
      id: el.id || null,
      className: (el.className || '').toString().slice(0, 140),
      text: norm(el.innerText).slice(0, 400),
    })),
    quoteLabelEls: quoteEls.map(el => ({
      tag: el.tagName,
      id: el.id || null,
      className: (el.className || '').toString().slice(0, 120),
      text: norm(el.innerText).slice(0, 200),
    })),
    quoteFields,
    planInputs,
    planCards,
    wizard,
    panes,
    actions,
    requiredHints,
    bodySnippet,
  };
}"""


def main() -> int:
    job_id = (sys.argv[1] if len(sys.argv) > 1 else DEFAULT_JOB).strip()
    get_settings.cache_clear()
    reset_engine()
    get_engine()
    from app.db import SessionLocal as DBSession

    settings = get_settings()
    portal = load_fidelity_portal_settings(settings)
    if not portal.live_enabled or not portal.credentials_present:
        print("Live portal / credentials not available — aborting")
        return 2

    db = DBSession()
    try:
        job = db.query(Job).filter(Job.id == job_id).one_or_none()
        if job is None or job.review is None:
            print(f"Job/review not found: {job_id}")
            return 2
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        values = prepare_basic_info_case_values(payload)
        coverage = payload.additional.coverage_preference
    finally:
        db.close()

    if values.missing_required:
        print("missing_required:", values.missing_required)
        return 3

    print(
        f"Inspect job={job_id} chassis={values.chassis!r} "
        f"coverage_preference={coverage!r}"
    )

    base = browser_config_from_settings(settings)
    cfg = BrowserSessionConfig(
        headless=base.headless,
        timeout_ms=base.timeout_ms,
        navigation_timeout_ms=base.navigation_timeout_ms,
        slow_mo_ms=base.slow_mo_ms,
        keep_open_ms=20_000 if not base.headless else 0,
        keep_open_until_closed=False,
        storage_state_path=base.storage_state_path,
        storage_state_save_path=base.storage_state_save_path,
    )

    deep: dict = {}

    async def _run():
        nonlocal deep
        async with BrowserSession(cfg) as session:
            result = await run_plan_details_discovery(
                session=session,
                portal=portal,
                values=values,
                coverage_preference=coverage,
            )
            # Discovery opens the page via session.new_page(); reuse it.
            pages = list(session.context.pages)
            page = pages[-1] if pages else None
            # Settle Plan Details UI; do not click anything further.
            if page is not None and result.next_clicked:
                await page.wait_for_timeout(2500)
                # If Choose Your Plan not yet in text, wait a bit more (no clicks).
                for _ in range(8):
                    body = ""
                    try:
                        body = await page.inner_text("body")
                    except Exception:  # noqa: BLE001
                        body = ""
                    if "Choose Your Plan" in body or "PlanDetails" in body:
                        break
                    await page.wait_for_timeout(750)
                deep = await page.evaluate(_DEEP_INSPECT_JS)
            return result

    result = run_playwright_coroutine(_run)
    out = {
        "job_id": job_id,
        "chassis": values.chassis,
        "coverage_preference": coverage,
        "discovery": {
            "success": result.success,
            "stopped_at": result.stopped_at,
            "next_clicked": result.next_clicked,
            "plan_details_reached": result.plan_details_reached,
            "errors": list(result.errors),
            "blockers": list(result.basic_info_blockers),
            "warnings": list(result.warnings),
            "draft_notes": list(result.draft_notes),
            "mulem_seen": bool(result.basic_info and result.basic_info.mulem_error_seen),
            "mulem_dismissed": bool(result.basic_info and result.basic_info.mulem_dismissed),
            "coverage_preference_match": result.coverage_preference_match,
            "plan_details_shallow": result.plan_details,
        },
        "deep_inspect": deep,
        "safety": {
            "selected_plan": False,
            "clicked_plan_details_next": False,
            "clicked_submit": False,
            "clicked_print": False,
            "clicked_pay": False,
        },
    }

    out_dir = settings.browser_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"plan_details_deep_inspect_{job_id[:8]}.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    print(
        f"success={result.success} next_clicked={result.next_clicked} "
        f"plan_details_reached={result.plan_details_reached}"
    )
    if deep:
        print("choose_roots=", deep.get("chooseYourPlanRootCount"))
        print("planInputs=", len(deep.get("planInputs") or []))
        print("planCards=", len(deep.get("planCards") or []))
        print("actions=", [a.get("text") for a in (deep.get("actions") or [])][:15])
        print("bodySnippet=", (deep.get("bodySnippet") or "")[:300])
    return 0 if result.plan_details_reached or result.next_clicked else 1


if __name__ == "__main__":
    raise SystemExit(main())
