"""
PASSIVE observer for a Fidelity United portal session driven by a HUMAN.

Opens a visible Chromium, logs in, optionally navigates to the Buy → VCC form (using
the verified navigation code), then NEVER clicks or types. The operator fills the
portal by hand; this script only READS the page and records, to
data/browser/observed_session_<timestamp>.json (written incrementally):

  * snapshots of every visible form section whenever something changes
    (controls: id / name / type / label / mandatory / disabled / options / value)
  * wizard step changes, portal popups (SweetAlert text), buttons
  * the order of clicks / changes the operator makes (ids + text, never typed values)
  * XHR / fetch calls (method + path + status only — no bodies)

Privacy: values of personal fields (name, Emirates ID, mobile, e-mail, chassis, TCF,
card number, licence no.) are stored only as a SHAPE (digits→9, letters→a/A).

Run:  .venv\\Scripts\\python.exe scripts\\observe_portal_session.py [--no-nav]
End:  close the Chromium window (or Ctrl+C).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.automation.browser.windows_loop import run_playwright_coroutine
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _ensure_logged_in,
)
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.runtime import FidelityBrowserFoundation
from app.config import get_settings

OUT_DIR = get_settings().browser_dir
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
OUT_JSON = OUT_DIR / f"observed_session_{STAMP}.json"
MAX_SECONDS = 90 * 60

# JS shared by init script and snapshots. Personal values → shape only.
_COMMON_JS = r"""
const SENSITIVE = /name|mobile|mail|emiratesid|compcrno|chassis|tcf|cardnumber|licen[cs]eno|licno|address|assrcode|poaddr/i;
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
const shape = (v) => String(v || '').replace(/[0-9]/g, '9').replace(/[A-Z]/g, 'A').replace(/[a-z]/g, 'a').slice(0, 40);
const isSensitive = (el) => SENSITIVE.test((el.id || '') + ' ' + (el.name || ''));
const safeValue = (el) => {
  if (el.type === 'password') return null;
  const v = el.value == null ? '' : String(el.value);
  return isSensitive(el) ? shape(v) : v.slice(0, 60);
};
const visible = (el) => {
  if (!el) return false;
  const s = getComputedStyle(el);
  if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0;
};
"""

INIT_JS = (
    "(() => { if (window.__obsInstalled) return; window.__obsInstalled = true; window.__obs = [];"
    + _COMMON_JS
    + r"""
  const desc = (el) => ({ tag: el.tagName, id: el.id || null, name: el.name || null,
    type: el.type || null, text: norm(el.innerText || '').slice(0, 60) });
  for (const ev of ['click', 'change']) {
    document.addEventListener(ev, (e) => {
      const t = e.target;
      if (!t || !t.tagName) return;
      const d = desc(t);
      d.event = ev;
      d.t = Date.now();
      if (ev === 'change' && /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName)) {
        d.value = (t.type === 'radio' || t.type === 'checkbox') ? (t.checked ? t.value : null) : safeValue(t);
        if (t.tagName === 'SELECT' && t.selectedIndex >= 0 && !isSensitive(t)) {
          d.selectedText = norm(t.options[t.selectedIndex].text).slice(0, 60);
        }
      }
      window.__obs.push(d);
      if (window.__obs.length > 400) window.__obs.shift();
    }, true);
  }
})();"""
)

SNAP_JS = (
    "() => {"
    + _COMMON_JS
    + r"""
  const labelOf = (el) => {
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) return l;
    }
    const box = el.closest('.form-group, [class*=col-]');
    return box ? box.querySelector('label') : null;
  };
  const out = { url: location.pathname + (location.hash || ''), title: document.title };

  // wizard steps (Basic Information / PlanDetails / AdditionalDetails / Summary)
  out.wizard = Array.from(document.querySelectorAll('#divWizard .steps li, .wizard .steps li'))
    .map(li => ({ text: norm(li.innerText).slice(0, 40), cls: li.className }));
  const cur = document.querySelector('#divWizard .steps li.current');
  out.currentStep = cur ? norm(cur.innerText).slice(0, 40) : null;

  // a visible SweetAlert / modal
  const m = document.querySelector('.swal2-popup, .sweet-alert.visible, .modal.show .modal-body, .modal.in .modal-body');
  out.modal = m && visible(m) ? norm(m.innerText).slice(0, 300) : null;

  out.sections = Array.from(document.querySelectorAll('.section-title, h3, h4, legend, .card-header'))
    .filter(visible).map(e => norm(e.innerText).slice(0, 60)).filter(Boolean).slice(0, 40);

  const controls = [];
  const seenRadio = new Set();
  for (const el of Array.from(document.querySelectorAll('input, select, textarea'))) {
    if (el.type === 'hidden') continue;
    const s2 = el.classList.contains('select2-hidden-accessible');
    let shown = visible(el);
    if (!shown && s2) {
      const sib = el.nextElementSibling;
      shown = !!sib && visible(sib);
    }
    if (!shown) continue;
    if (el.type === 'radio') {
      const key = el.name;
      if (seenRadio.has(key)) continue;
      seenRadio.add(key);
      const group = Array.from(document.querySelectorAll('input[type=radio]'))
        .filter(r => r.name === key);
      const lab = labelOf(el);
      controls.push({ kind: 'radio', name: key, id: el.id || null,
        label: lab ? norm(lab.innerText).replace(/\*/g, '').trim().slice(0, 70) : null,
        mandatory: !!(lab && /mandatory|required/i.test(lab.className || '')),
        disabled: group.every(r => r.disabled),
        options: group.map(r => r.value),
        checked: (group.find(r => r.checked) || {}).value || null });
      continue;
    }
    const lab = labelOf(el);
    const c = { kind: el.tagName.toLowerCase(), type: el.type || null,
      id: el.id || null, name: el.name || null,
      label: lab ? norm(lab.innerText).replace(/\*/g, '').trim().slice(0, 70) : null,
      mandatory: !!((lab && /mandatory|required/i.test(lab.className || '')) || el.required
        || el.getAttribute('data-val-required') != null),
      disabled: !!el.disabled, readOnly: !!el.readOnly, select2: s2,
      placeholder: el.placeholder || null,
      maxLength: el.maxLength > 0 ? el.maxLength : null,
      value: safeValue(el) };
    if (el.tagName === 'SELECT') {
      c.options = Array.from(el.options).map(o => norm(o.text)).slice(0, 80);
      const sel = el.options[el.selectedIndex];
      c.selectedText = sel && !isSensitive(el) ? norm(sel.text).slice(0, 60) : (sel ? shape(sel.text) : null);
    }
    controls.push(c);
  }
  out.controls = controls;
  out.mandatoryEmpty = controls.filter(c => c.mandatory && !c.disabled
    && (c.kind === 'radio' ? !c.checked : !(c.value || '').length)).map(c => c.label || c.id || c.name);

  out.buttons = Array.from(document.querySelectorAll('button, a.btn, input[type=submit], input[type=button], .steps a, .actions a'))
    .filter(visible).map(b => ({ tag: b.tagName, id: b.id || null,
      text: norm(b.innerText || b.value || '').slice(0, 50), cls: (b.className || '').toString().slice(0, 50) }))
    .slice(0, 40);

  // plain text of summary-like key/value areas (no personal values: shape only for long numbers)
  out.textSample = norm(document.body.innerText).slice(0, 1500)
    .replace(/[0-9]{6,}/g, (x) => shape(x));
  return out;
}"""
)


def _sig(snap: dict) -> str:
    stable = {
        "url": snap.get("url"),
        "step": snap.get("currentStep"),
        "modal": snap.get("modal"),
        "controls": [
            (c.get("id") or c.get("name"), c.get("disabled"), c.get("value"), c.get("checked"),
             c.get("selectedText"))
            for c in snap.get("controls", [])
        ],
    }
    return hashlib.sha1(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()


class Recorder:
    def __init__(self) -> None:
        self.report: dict = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "note": "PASSIVE observation — operator drove the portal; personal values are shapes only.",
            "snapshots": [],
            "events": [],
            "modals": [],
            "network": [],
        }
        self._last_sig: dict[int, str] = {}
        self._seen_modal: set[str] = set()
        self._shots = 0

    def save(self) -> None:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(
            json.dumps(self.report, indent=1, ensure_ascii=False), encoding="utf-8"
        )

    async def observe(self, idx: int, page) -> None:
        try:
            events = await page.evaluate(
                "() => { const o = window.__obs || []; window.__obs = []; return o; }"
            )
        except Exception:  # noqa: BLE001 — page navigating
            return
        for e in events:
            e["page"] = idx
            self.report["events"].append(e)
        try:
            snap = await page.evaluate(SNAP_JS)
        except Exception:  # noqa: BLE001
            return
        snap["page"] = idx
        snap["at"] = datetime.now(timezone.utc).isoformat()
        modal = snap.get("modal")
        if modal and modal not in self._seen_modal:
            self._seen_modal.add(modal)
            self.report["modals"].append({"at": snap["at"], "step": snap.get("currentStep"), "text": modal})
            print("MODAL:", ascii(modal[:120]), flush=True)
        sig = _sig(snap)
        if self._last_sig.get(idx) == sig:
            if events:
                self.save()
            return
        # debounce: only record once the page has been stable for ~1s
        await asyncio.sleep(1.0)
        try:
            snap2 = await page.evaluate(SNAP_JS)
        except Exception:  # noqa: BLE001
            return
        snap2["page"] = idx
        snap2["at"] = datetime.now(timezone.utc).isoformat()
        if _sig(snap2) != sig:
            return  # still changing; next loop will catch it
        self._last_sig[idx] = sig
        step_changed = (
            not self.report["snapshots"]
            or self.report["snapshots"][-1].get("currentStep") != snap2.get("currentStep")
            or self.report["snapshots"][-1].get("url") != snap2.get("url")
        )
        self.report["snapshots"].append(snap2)
        if step_changed and self._shots < 40:
            self._shots += 1
            try:
                await page.screenshot(
                    path=str(OUT_DIR / f"observed_{STAMP}_{self._shots:02d}.png"),
                    full_page=True,
                )
            except Exception:  # noqa: BLE001
                pass
        self.save()
        print(
            f"SNAPSHOT #{len(self.report['snapshots'])} step={ascii(snap2.get('currentStep'))} "
            f"url={snap2.get('url')!r} controls={len(snap2.get('controls', []))} "
            f"mandatory_empty={len(snap2.get('mandatoryEmpty', []))}",
            flush=True,
        )


async def main() -> None:
    portal = load_fidelity_portal_settings()
    if not portal.live_enabled or not portal.credentials_present:
        raise SystemExit("Live portal disabled or credentials missing")

    rec = Recorder()
    foundation = FidelityBrowserFoundation()
    cfg = replace(
        foundation.browser_config,
        headless=False,  # visible: the operator drives it
        keep_open_until_closed=False,
        keep_open_ms=0,
        slow_mo_ms=0,
    )
    async with foundation.create_session(cfg) as session:
        context = session.context
        await context.add_init_script(INIT_JS)

        pages: list = []

        def _track(p) -> None:
            pages.append(p)
            p.on(
                "response",
                lambda r: rec.report["network"].append(
                    {
                        "m": r.request.method,
                        "path": re.sub(r"\?.*$", "", r.url.split("//", 1)[-1])[-90:],
                        "status": r.status,
                    }
                )
                if r.request.resource_type in ("xhr", "fetch")
                else None,
            )

        context.on("page", _track)
        page = await session.new_page()
        _track(page)
        bi = BasicInfoTestRunResult(success=False, stopped_at="start")
        await _ensure_logged_in(page, session, portal, bi)
        await page.evaluate(INIT_JS) if False else None  # init script covers new docs
        try:
            await page.evaluate(
                "(src) => { (0, eval)(src); }", INIT_JS
            )  # current document too
        except Exception:  # noqa: BLE001
            pass

        if "--no-nav" not in sys.argv:
            from app.automation.fidelity.vcc_workflow import _navigate_buy_vcc

            try:
                await _navigate_buy_vcc(page, bi)
                print("NAVIGATED: Buy -> Individual -> VCC form is open", flush=True)
            except Exception as exc:  # noqa: BLE001
                print("NAV FAILED (operator can navigate manually):", ascii(exc)[:200], flush=True)

        print("READY: the browser is yours. Fill the portal by hand; close the window to end.", flush=True)
        started = time.time()
        while time.time() - started < MAX_SECONDS:
            alive = [p for p in pages if not p.is_closed()]
            if not alive:
                break
            for idx, p in enumerate(pages):
                if p.is_closed():
                    continue
                await rec.observe(idx, p)
            await asyncio.sleep(1.2)
        rec.report["ended_at"] = datetime.now(timezone.utc).isoformat()
        rec.save()
        print("ENDED: saved", OUT_JSON.name, flush=True)


if __name__ == "__main__":
    try:
        run_playwright_coroutine(main)
    except KeyboardInterrupt:
        print("interrupted", flush=True)
