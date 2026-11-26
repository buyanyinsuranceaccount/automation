"""
Live dump: Additional Details premium DOM + Plan Details Submit Quotation controls.

Stops BEFORE Submit / Print / Pay.
Usage:
  .\\.venv\\Scripts\\python.exe scripts\\inspect_premium_and_submit.py [job_id]
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["PLAYWRIGHT_KEEP_OPEN_UNTIL_CLOSED"] = "false"
os.environ["PLAYWRIGHT_KEEP_OPEN_MS"] = "2000"
os.environ.setdefault("PLAYWRIGHT_HEADLESS", "false")

_DUMP_JS = r"""() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const s = window.getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const describe = (el) => {
    if (!el) return null;
    const s = window.getComputedStyle(el);
    let label = '';
    if (el.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab) label = norm(lab.innerText);
    }
    if (!label) {
      const wrap = el.closest('label');
      if (wrap) label = norm(wrap.innerText);
    }
    if (!label && el.parentElement) label = norm(el.parentElement.innerText).slice(0, 160);
    return {
      tag: el.tagName,
      id: el.id || null,
      name: el.name || null,
      type: el.getAttribute('type'),
      className: (el.className || '').toString().slice(0, 160),
      href: el.getAttribute('href'),
      value: el.value != null ? String(el.value).slice(0, 80) : null,
      text: norm(el.innerText || el.textContent || '').slice(0, 160),
      label: label.slice(0, 160),
      disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      visible: visible(el),
      display: s.display,
      opacity: s.opacity,
      rect: (() => {
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
      })(),
    };
  };

  const p0 = document.getElementById('divWizard-p-0');
  const p1 = document.getElementById('divWizard-p-1');
  const p2 = document.getElementById('divWizard-p-2');
  const p3 = document.getElementById('divWizard-p-3');
  const paneState = [p0, p1, p2, p3].map((p, i) => {
    if (!p) return { id: `divWizard-p-${i}`, missing: true };
    const s = window.getComputedStyle(p);
    return {
      id: p.id,
      className: (p.className || '').toString().slice(0, 120),
      display: s.display,
      visibility: s.visibility,
      current: /\bcurrent\b/i.test(p.className || ''),
      textHead: norm(p.innerText).slice(0, 240),
    };
  });

  const roots = [p1, p2, document.body].filter(Boolean);
  const moneyish = [];
  const premiumish = [];
  const inputs = [];
  for (const root of roots) {
    for (const el of Array.from(root.querySelectorAll('input, select, textarea, span, td, th, label, strong, b, div, p, h1, h2, h3, h4')).slice(0, 1200)) {
      if (!visible(el)) continue;
      const id = el.id || '';
      const name = el.name || '';
      const text = norm(el.innerText || el.textContent || '');
      const val = el.value != null ? String(el.value) : '';
      const blob = `${id} ${name} ${text} ${val}`;
      if (/net\s*to\s*pay|nett?opay|amount\s*payable|total\s*premium|gross\s*premium|premium\s*summary|net\s*premium|commission/i.test(blob)) {
        premiumish.push(describe(el));
      }
      if (/[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+\.[0-9]{2}/.test(val || text) &&
          /aed|premium|pay|amount|total|net|fee|vat|commission|quote/i.test(blob)) {
        moneyish.push(describe(el));
      }
      if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') {
        if (/premium|pay|amount|net|quote|ref|total|vat|comm/i.test(`${id} ${name}`)) {
          inputs.push(describe(el));
        }
      }
      if (premiumish.length >= 40 && moneyish.length >= 40 && inputs.length >= 40) break;
    }
  }

  const controls = Array.from(document.querySelectorAll('a,button,input[type=button],input[type=submit]'))
    .map(describe)
    .filter(c => c && /submit|print|previous|next|pay|issue|quotation|document/i.test(
      `${c.text || ''} ${c.value || ''} ${c.id || ''} ${c.name || ''} ${c.label || ''}`
    ))
    .slice(0, 60);

  const submitExact = controls.filter(c => /^\s*submit\s+quotation\s*$/i.test(c.text || c.value || ''));
  const printExact = controls.filter(c => /^\s*print\s+documents\s*$/i.test(c.text || c.value || ''));

  return {
    url: location.href,
    paneState,
    premiumish: premiumish.slice(0, 40),
    moneyish: moneyish.slice(0, 40),
    premiumInputs: inputs.slice(0, 40),
    navControls: controls,
    submitQuotationExact: submitExact,
    printDocumentsExact: printExact,
  };
}"""


def main() -> int:
    from app.automation.browser.windows_loop import run_playwright_coroutine
    from app.automation.fidelity.case_prep import prepare_basic_info_case_values
    from app.automation.fidelity.credentials import load_fidelity_portal_settings
    from app.automation.fidelity.plan_details_automation import (
        run_plan_details_automation,
        _capture_premium_summary,
        _additional_details_step_active,
    )
    from app.automation.fidelity.plan_details_discovery import _plan_details_step_active
    from app.automation.fidelity.quotation_workflow import _click_wizard_previous
    from app.automation.fidelity.quotation_workflow import QuotationWorkflowResult
    from dataclasses import replace

    from app.automation.browser.session import BrowserSession, browser_config_from_settings
    from app.config import get_settings
    from app.db import get_engine
    import app.db as dbmod
    from app.models import Job, ReviewStatus
    from app.review_schema import ReviewPayload

    get_settings.cache_clear()
    settings = get_settings()
    get_engine()
    db = dbmod.SessionLocal()

    job_id = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    if not job_id:
        job_id = "a971cb8b-c332-453d-b959-c142c6528584"
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job or not job.review or job.review.status != ReviewStatus.confirmed:
        print("ERROR: confirmed job required")
        return 2

    portal = load_fidelity_portal_settings(settings)
    payload = ReviewPayload.model_validate_json(job.review.payload_json)
    values = prepare_basic_info_case_values(payload)
    print(f"JOB={job.id}")
    print("MODE=inspect_premium_and_submit (no submit/print/pay)")

    async def _run():
        cfg = replace(
            browser_config_from_settings(settings),
            keep_open_until_closed=False,
            keep_open_ms=2000,
            headless=False,
        )
        async with BrowserSession(cfg) as session:
            plan = await run_plan_details_automation(
                session=session,
                portal=portal,
                values=values,
                plan_key="tpl",
                coverage_preference=payload.additional.coverage_preference,
                resume_from_plan_details=False,
                human_wait_ms=120_000,
            )
            pages = list(session.context.pages)
            page = pages[-1] if pages else await session.new_page()
            dump_additional = None
            dump_after_previous = None
            capture = None
            previous_ok = False

            on_additional = await _additional_details_step_active(page)
            on_plan = await _plan_details_step_active(page)
            # Always dump current wizard state for diagnosis
            dump_current = await page.evaluate(_DUMP_JS)
            if on_additional or plan.additional_details_reached:
                # Wait longer for premium calculation UI
                for _ in range(15):
                    capture = await _capture_premium_summary(page)
                    if capture.get("net_to_pay"):
                        break
                    await page.wait_for_timeout(1000)
                dump_additional = await page.evaluate(_DUMP_JS)
                if await _additional_details_step_active(page):
                    proxy = QuotationWorkflowResult(success=False, stopped_at="inspect")
                    previous_ok = await _click_wizard_previous(page, proxy)
                    await page.wait_for_timeout(1500)
                    dump_after_previous = await page.evaluate(_DUMP_JS)
                on_additional = await _additional_details_step_active(page)
                on_plan = await _plan_details_step_active(page)
            elif on_plan or plan.plan_details_reached:
                dump_after_previous = await page.evaluate(_DUMP_JS)

            return {
                "plan": plan.to_sanitized_dict(),
                "on_additional": on_additional,
                "on_plan_details": on_plan,
                "previous_ok": previous_ok,
                "capture_helper": capture,
                "dump_current": dump_current,
                "dump_additional": dump_additional,
                "dump_after_previous": dump_after_previous,
            }

    result = run_playwright_coroutine(_run)
    db.close()

    out = settings.browser_dir / f"premium_submit_inspect_{job.id[:8]}.json"
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(f"RESULT_FILE={out}")
    plan = result.get("plan") or {}
    print(f"plan_selected={plan.get('plan_selected')} additional={plan.get('additional_details_reached')}")
    print(f"net_to_pay_plan={plan.get('net_to_pay')}")
    cap = result.get("capture_helper") or {}
    print(f"capture_net_to_pay={cap.get('net_to_pay')}")
    print(f"previous_ok={result.get('previous_ok')}")
    for label, key in (("additional", "dump_additional"), ("after_previous", "dump_after_previous")):
        dump = result.get(key) or {}
        print(f"{label}_submit_exact={len(dump.get('submitQuotationExact') or [])}")
        print(f"{label}_print_exact={len(dump.get('printDocumentsExact') or [])}")
        print(f"{label}_premiumish={len(dump.get('premiumish') or [])}")
        print(f"{label}_moneyish={len(dump.get('moneyish') or [])}")
        for item in (dump.get("submitQuotationExact") or [])[:3]:
            print("  submit:", item)
        for item in (dump.get("premiumish") or [])[:8]:
            print("  premium:", {k: item.get(k) for k in ('tag','id','name','value','text','label','visible')})
        for item in (dump.get("moneyish") or [])[:8]:
            print("  money:", {k: item.get(k) for k in ('tag','id','name','value','text','label','visible')})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
