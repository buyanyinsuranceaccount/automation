"""
Authorized diagnostic: why Next says Mobile/Email mandatory when fields look filled.

Does not Submit / Print / Pay. Clicks Next once only to observe validation.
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
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _ensure_logged_in,
    _fill_basic_info,
    _fill_step1,
    _pause_then_dismiss_ok,
    _proceed_and_dismiss_mulem,
    _read_swal_message,
    _record,
)
from app.automation.fidelity.case_prep import (
    emirates_id_digits,
    prepare_basic_info_case_values,
)
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity import selectors as sel
from app.config import get_settings
from app.db import get_engine, reset_engine
from app.models import Job, ReviewStatus
from app.review_schema import ReviewPayload

DEFAULT_JOB = "89a9a044-20e4-4013-8dd6-b54080b5936f"

AUDIT_JS = """() => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const dumpOne = (el) => {
    if (!el) return null;
    const s = getComputedStyle(el);
    let jq = null;
    try {
      if (window.jQuery) {
        const $el = window.jQuery(el);
        jq = {
          validFn: typeof $el.valid === 'function' ? $el.valid() : null,
          hasValidClass: $el.hasClass('valid'),
          hasErrorClass: $el.hasClass('error') || $el.hasClass('input-validation-error'),
        };
      }
    } catch (e) {
      jq = { error: String(e) };
    }
    return {
      tag: el.tagName,
      type: el.type || null,
      id: el.id || null,
      name: el.name || null,
      value: el.value != null ? String(el.value) : null,
      valueLen: el.value != null ? String(el.value).trim().length : 0,
      defaultValue: el.defaultValue != null ? String(el.defaultValue) : null,
      placeholder: el.getAttribute('placeholder'),
      required: !!el.required,
      disabled: !!el.disabled,
      readOnly: !!el.readOnly,
      autocomplete: el.getAttribute('autocomplete'),
      className: (el.className || '').toString().slice(0, 160),
      display: s.display,
      visibility: s.visibility,
      opacity: s.opacity,
      rect: (() => {
        const r = el.getBoundingClientRect();
        return { w: Math.round(r.width), h: Math.round(r.height), t: Math.round(r.top) };
      })(),
      ariaInvalid: el.getAttribute('aria-invalid'),
      dataVal: el.getAttribute('data-val'),
      dataValRequired: el.getAttribute('data-val-required'),
      dataValRegex: el.getAttribute('data-val-regex'),
      dataValRegexPattern: el.getAttribute('data-val-regex-pattern'),
      jquery: jq,
    };
  };

  const byCss = (css) => Array.from(document.querySelectorAll(css)).map(dumpOne);
  const byNameContains = (frag) => Array.from(document.querySelectorAll('input,textarea,select'))
    .filter(el => ((el.name || '') + (el.id || '')).toLowerCase().includes(frag))
    .map(dumpOne);

  let validatorSummary = null;
  try {
    if (window.jQuery) {
      const $form = window.jQuery('form').first();
      const v = $form.data('validator');
      validatorSummary = {
        formCount: window.jQuery('form').length,
        hasValidator: !!v,
        errorList: v && v.errorList
          ? v.errorList.slice(0, 20).map(e => ({
              message: e.message,
              elementId: e.element && e.element.id,
              elementName: e.element && e.element.name,
              elementValue: e.element ? String(e.element.value || '').slice(0, 80) : null,
            }))
          : null,
        invalidKeys: v && v.invalid ? Object.keys(v.invalid).slice(0, 40) : null,
      };
    }
  } catch (e) {
    validatorSummary = { error: String(e) };
  }

  const labels = Array.from(document.querySelectorAll('label')).filter(l =>
    /mobile|email/i.test(l.innerText || '')
  ).slice(0, 20).map(l => ({
    text: norm(l.innerText).slice(0, 80),
    htmlFor: l.getAttribute('for'),
    className: (l.className || '').toString().slice(0, 80),
  }));

  return {
    byIdMob: byCss('#PolAssrMob'),
    byIdMail: byCss('#PolAssrMail'),
    byNameMobile: byCss('[name=\"Policy.PolAssrMobile\"]'),
    byNameEmail: byCss('[name=\"Policy.PolAssrEmail\"]'),
    nameContainsMob: byNameContains('mob'),
    nameContainsMail: byNameContains('mail'),
    nameContainsEmail: byNameContains('email'),
    labels,
    validatorSummary,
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
    db = DBSession()
    try:
        job = db.query(Job).filter(Job.id == job_id).one()
        if job.review is None or job.review.status != ReviewStatus.confirmed:
            print("Review not confirmed")
            return 2
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        values = prepare_basic_info_case_values(payload)
    finally:
        db.close()

    print(
        f"Audit job={job_id} mobile_len={len(values.mobile or '')} "
        f"email_len={len(values.email or '')}"
    )
    base = browser_config_from_settings(settings)
    cfg = BrowserSessionConfig(
        headless=base.headless,
        timeout_ms=base.timeout_ms,
        navigation_timeout_ms=base.navigation_timeout_ms,
        slow_mo_ms=base.slow_mo_ms,
        keep_open_ms=12_000 if not base.headless else 0,
        keep_open_until_closed=False,
        storage_state_path=base.storage_state_path,
        storage_state_save_path=base.storage_state_save_path,
    )

    async def _run():
        out: dict = {"job_id": job_id}
        async with BrowserSession(cfg) as session:
            bi = BasicInfoTestRunResult(
                success=False,
                stopped_at="start",
                portal_url=portal.portal_url,
            )
            page = await session.new_page()
            await _ensure_logged_in(page, session, portal, bi)
            from app.automation.fidelity.basic_info_test import (
                _navigate_renew_individual,
            )

            await _navigate_renew_individual(page)
            _record(bi, "nav.renew_individual", "filled")
            await _fill_step1(page, values, bi)
            await _proceed_and_dismiss_mulem(
                page,
                bi,
                expected_emirates_id_digits=emirates_id_digits(values.emirates_id),
            )
            if not bi.basic_info_reached:
                out["stopped"] = "no_basic_info"
                out["errors"] = bi.errors
                return out

            # Snapshot BEFORE our fill
            out["before_fill"] = await page.evaluate(AUDIT_JS)

            await _fill_basic_info(page, values, bi)

            # Snapshot AFTER fill (before Next)
            out["after_fill"] = await page.evaluate(AUDIT_JS)
            out["field_results"] = [
                {"field_id": f.field_id, "status": f.status, "detail": f.detail}
                for f in bi.field_results
                if "mobile" in f.field_id
                or "email" in f.field_id
                or "contact_dup" in f.field_id
            ]
            # Explicit dup lens for the regression assertion in the log
            by_name_m = (out["after_fill"] or {}).get("byNameMobile") or []
            by_name_e = (out["after_fill"] or {}).get("byNameEmail") or []
            out["after_fill_dup_lens"] = {
                "EmailPolAssrMobile": next(
                    (x.get("valueLen") for x in by_name_m if x.get("id") == "EmailPolAssrMobile"),
                    None,
                ),
                "EmailPolAssrEmail": next(
                    (x.get("valueLen") for x in by_name_e if x.get("id") == "EmailPolAssrEmail"),
                    None,
                ),
            }

            # Click Next once to observe validation message (no submit/pay)
            next_btn = page.get_by_role(
                "link", name=__import__("re").compile(r"^next$", __import__("re").I)
            )
            if await next_btn.count() == 0:
                next_btn = page.locator("a,button").filter(
                    has_text=__import__("re").compile(r"^\s*next\s*$", __import__("re").I)
                )
            await next_btn.first.click(force=True, timeout=10000)
            await page.wait_for_timeout(1500)
            alert = await _read_swal_message(page)
            out["after_next_alert"] = alert
            out["after_next_dom"] = await page.evaluate(AUDIT_JS)
            if alert:
                await _pause_then_dismiss_ok(page, pause_ms=2000)
            out["bi_errors"] = list(bi.errors)
            out["bi_warnings"] = list(bi.warnings)
            return out

    result = run_playwright_coroutine(_run)
    path = settings.browser_dir / f"mobile_email_audit_{job_id[:8]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Wrote {path}")
    print("after_fill mob=", json.dumps((result.get("after_fill") or {}).get("byIdMob"), indent=2)[:800])
    print("after_fill mail=", json.dumps((result.get("after_fill") or {}).get("byIdMail"), indent=2)[:800])
    print("validator=", json.dumps((result.get("after_fill") or {}).get("validatorSummary"), indent=2)[:1200])
    print("alert=", result.get("after_next_alert"))
    print(
        "after_next mob valueLens=",
        [
            x.get("valueLen")
            for x in ((result.get("after_next_dom") or {}).get("byIdMob") or [])
        ],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
