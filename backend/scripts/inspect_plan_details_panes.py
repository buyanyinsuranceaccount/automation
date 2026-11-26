"""Dump wizard panes after Basic-Info Next (no plan select / no further Next)."""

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

PANE_JS = """() => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const pane = (id) => {
    const el = document.getElementById(id);
    if (!el) return null;
    const inputs = Array.from(el.querySelectorAll('input, select, textarea, button, a')).map((inp) => {
      let label = '';
      if (inp.id) {
        const lab = document.querySelector('label[for=\"' + inp.id + '\"]');
        if (lab) label = norm(lab.innerText);
      }
      const opts = inp.tagName === 'SELECT'
        ? Array.from(inp.options || []).slice(0, 40).map((o) => ({
            value: o.value,
            text: norm(o.textContent).slice(0, 100),
            selected: !!o.selected,
          }))
        : null;
      return {
        tag: inp.tagName,
        type: inp.type || null,
        id: inp.id || null,
        name: inp.name || null,
        value: inp.value != null ? String(inp.value).slice(0, 120) : null,
        checked: !!inp.checked,
        disabled: !!inp.disabled,
        className: (inp.className || '').toString().slice(0, 100),
        label: label.slice(0, 120),
        text: norm(inp.innerText || '').slice(0, 100),
        href: inp.getAttribute && inp.getAttribute('href'),
        options: opts,
      };
    });
    const blocks = Array.from(el.querySelectorAll(
      '.card, .panel, table, [id*=\"Plan\"], [id*=\"plan\"], [id*=\"Quote\"], [id*=\"quote\"], [class*=\"plan\"], [class*=\"cover\"]'
    )).slice(0, 50).map((b) => ({
      tag: b.tagName,
      id: b.id || null,
      className: (b.className || '').toString().slice(0, 120),
      text: norm(b.innerText).slice(0, 250),
    }));
    const labels = Array.from(el.querySelectorAll('label, .control-label, .title, th')).map((l) => ({
      text: norm(l.innerText).slice(0, 120),
      className: (l.className || '').toString().slice(0, 100),
      for: l.getAttribute('for'),
      color: getComputedStyle(l).color,
    })).filter((x) => x.text).slice(0, 60);
    return {
      id,
      className: (el.className || '').toString(),
      display: getComputedStyle(el).display,
      textLen: norm(el.innerText).length,
      textHead: norm(el.innerText).slice(0, 500),
      htmlLen: (el.innerHTML || '').length,
      inputs,
      blocks,
      labels,
    };
  };

  const mandatoryEmpty = [];
  document.querySelectorAll('label.mandatory, .control-label.mandatory, label[class*=\"mandat\"]').forEach((lab) => {
    const forId = lab.getAttribute('for');
    let el = forId ? document.getElementById(forId) : null;
    if (!el && forId) {
      el = document.querySelector('[name=\"' + forId + '\"]') || document.querySelector('[id=\"' + forId + '\"]');
    }
    let filled = null;
    if (el) {
      if (el.type === 'radio') {
        filled = !!document.querySelector('input[type=radio][name=\"' + el.name + '\"]:checked');
      } else if (el.tagName === 'SELECT') {
        filled = !!(el.value && String(el.value).trim());
      } else {
        filled = !!(el.value && String(el.value).trim());
      }
    } else if (forId) {
      const radios = document.querySelectorAll('input[type=radio][name=\"' + forId + '\"]');
      if (radios.length) {
        filled = !!document.querySelector('input[type=radio][name=\"' + forId + '\"]:checked');
      }
    }
    mandatoryEmpty.push({
      label: norm(lab.innerText).slice(0, 80),
      for: forId,
      filled,
      color: getComputedStyle(lab).color,
    });
  });

  let modalText = null;
  const swal = document.querySelector('.swal2-container, .sweet-alert, .modal.show');
  if (swal) modalText = norm(swal.innerText).slice(0, 300);

  const steps = Array.from(document.querySelectorAll(
    '#divWizard-t-0, #divWizard-t-1, #divWizard-t-2, #divWizard-t-3, #divWizard li'
  )).map((el) => ({
    id: el.id || null,
    text: norm(el.innerText).slice(0, 60),
    className: (el.className || '').toString().slice(0, 80),
    href: el.getAttribute('href'),
  }));

  const planish = Array.from(document.querySelectorAll(
    '[id*=\"Plan\" i], [id*=\"plan\" i], [id*=\"Quote\" i], [id*=\"Cover\" i], [name*=\"Plan\" i], [name*=\"Cover\" i]'
  )).slice(0, 80).map((el) => ({
    tag: el.tagName,
    id: el.id || null,
    name: el.name || null,
    type: el.type || null,
    value: el.value != null ? String(el.value).slice(0, 80) : null,
    display: getComputedStyle(el).display,
    text: norm(el.innerText || '').slice(0, 120),
  }));

  // Driving experience / NCD snapshot (known Next blockers)
  const drv = document.querySelector('#ddldrvexperience');
  const ncd = document.querySelector('#VehicleNcd');
  return {
    p0: pane('divWizard-p-0'),
    p1: pane('divWizard-p-1'),
    p2: pane('divWizard-p-2'),
    steps,
    mandatoryEmpty: mandatoryEmpty.filter((m) => m.filled === false || m.filled === null).slice(0, 50),
    mandatoryAllSample: mandatoryEmpty.slice(0, 50),
    modalText,
    planish,
    bodyHasChoosePlan: /choose\\s*your\\s*plan/i.test(document.body.innerText || ''),
    drivingExperience: drv ? { id: drv.id, value: drv.value, disabled: !!drv.disabled } : null,
    ncd: ncd ? { id: ncd.id, value: ncd.value, text: ncd.options && ncd.selectedIndex >= 0 ? norm(ncd.options[ncd.selectedIndex].text) : null } : null,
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
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        values = prepare_basic_info_case_values(payload)
        coverage = payload.additional.coverage_preference
    finally:
        db.close()

    print(f"Pane dump job={job_id} chassis={values.chassis!r} coverage={coverage!r}")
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
        async with BrowserSession(cfg) as session:
            result = await run_plan_details_discovery(
                session=session,
                portal=portal,
                values=values,
                coverage_preference=coverage,
            )
            page = list(session.context.pages)[-1]
            await page.wait_for_timeout(3000)
            dump = await page.evaluate(PANE_JS)
            return result, dump

    result, dump = run_playwright_coroutine(_run)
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
            "draft_notes": list(result.draft_notes),
            "coverage_preference_match": result.coverage_preference_match,
        },
        "pane_dump": dump,
        "safety": {
            "selected_plan": False,
            "clicked_plan_details_next": False,
            "submit": False,
            "print": False,
            "pay": False,
        },
    }
    path = settings.browser_dir / f"plan_details_pane_dump_{job_id[:8]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Wrote {path}")
    p1 = dump.get("p1") or {}
    print(
        f"p0_display={(dump.get('p0') or {}).get('display')} "
        f"p1_display={p1.get('display')} p1_textLen={p1.get('textLen')} "
        f"p1_htmlLen={p1.get('htmlLen')} p1_inputs={len(p1.get('inputs') or [])}"
    )
    print("p1_textHead=", (p1.get("textHead") or "")[:200])
    print("mandatoryEmpty=", json.dumps(dump.get("mandatoryEmpty"), indent=2)[:2000])
    print("drivingExperience=", dump.get("drivingExperience"), "ncd=", dump.get("ncd"))
    print("modal=", dump.get("modalText"))
    print("planish_count=", len(dump.get("planish") or []))
    print("bodyHasChoosePlan=", dump.get("bodyHasChoosePlan"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
