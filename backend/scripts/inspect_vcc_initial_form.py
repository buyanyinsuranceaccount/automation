"""
Read-only discovery of the Buy → VCC initial form (Fidelity United).

Navigates Motor → New Quotation → Buy Insurance… → Individual → VCC and dumps the
REAL controls (ids, names, classes, options, masks) of the initial form to
data/browser/vcc_initial_form_discovery.json (+ screenshots).

It NEVER clicks Proceed To Quote, so no draft/inquiry is created. Only the Buy tile and
the Individual / VCC toggles are clicked. A few synthetic values are typed into fields
(never submitted) purely to observe masks and the Dubai-TCF conditional field.

Run:  .venv\\Scripts\\python.exe scripts\\inspect_vcc_initial_form.py
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.automation.browser.windows_loop import run_playwright_coroutine
from app.automation.fidelity import vcc_selectors as vsel
from app.automation.fidelity.basic_info_test import (
    BasicInfoTestRunResult,
    _dismiss_ok_modals,
    _ensure_logged_in,
    _modal_or_error_visible,
    _open_motor_new_quotation,
)
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.runtime import FidelityBrowserFoundation
from app.config import get_settings

OUT_DIR = get_settings().browser_dir

_DUMP_CONTROLS_JS = r"""() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const labelFor = (el) => {
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) return norm(l.innerText);
    }
    const box = el.closest('.form-group, [class*=col-]');
    const l2 = box && box.querySelector('label');
    return l2 ? norm(l2.innerText) : null;
  };
  const out = { controls: [], buttons: [], tiles: [], toggles: [] };
  for (const el of Array.from(document.querySelectorAll('input, select, textarea'))) {
    const s2 = el.classList.contains('select2-hidden-accessible');
    // select2-hidden selects are the real model; show them even if visually hidden
    if (!visible(el) && !s2) continue;
    if (el.type === 'hidden') continue;
    const item = {
      tag: el.tagName, type: el.type || null, id: el.id || null, name: el.name || null,
      className: (el.className || '').toString().slice(0, 160),
      label: labelFor(el), placeholder: el.placeholder || null,
      required: !!el.required || el.getAttribute('data-val-required') != null
        || /mandatory/i.test(labelFor(el) || ''),
      readOnly: !!el.readOnly, disabled: !!el.disabled,
      maxLength: el.maxLength > 0 ? el.maxLength : null,
      value: el.type === 'password' ? null : (el.value || '').slice(0, 60),
      select2: s2,
      dataAttrs: Array.from(el.attributes).filter(a => a.name.startsWith('data-'))
        .map(a => a.name + '=' + a.value.slice(0, 60)).slice(0, 8),
    };
    if (el.tagName === 'SELECT') {
      item.options = Array.from(el.options).map(o => norm(o.text)).slice(0, 120);
    }
    out.controls.push(item);
  }
  for (const el of Array.from(document.querySelectorAll('button, a.btn, input[type=submit], input[type=button]'))) {
    if (!visible(el)) continue;
    out.buttons.push({
      tag: el.tagName, id: el.id || null, className: (el.className || '').toString().slice(0, 140),
      text: norm(el.innerText || el.value || '').slice(0, 60),
      type: el.type || null, disabled: !!el.disabled,
    });
  }
  const interesting = /buy\s+insurance|renew\s+my\s+own|^\s*(individual|corporate|vcc|heyaza|used)\s*$/i;
  const seen = new Set();
  for (const el of Array.from(document.querySelectorAll('div,a,button,span,label,li,input'))) {
    if (!visible(el)) continue;
    const t = norm(el.innerText || el.value || '');
    if (!t || t.length > 60 || !interesting.test(t)) continue;
    // innermost only
    if (Array.from(el.children).some(c => interesting.test(norm(c.innerText || '')))) continue;
    const key = el.tagName + '|' + el.id + '|' + t;
    if (seen.has(key)) continue;
    seen.add(key);
    const chain = [];
    let p = el;
    for (let i = 0; i < 3 && p; i++, p = p.parentElement) {
      chain.push({ tag: p.tagName, id: p.id || null,
        className: (p.className || '').toString().slice(0, 100) });
    }
    const rec = { text: t, tag: el.tagName, id: el.id || null, name: el.name || null,
      className: (el.className || '').toString().slice(0, 120),
      checked: el.checked === undefined ? null : !!el.checked, chain };
    if (/individual|corporate|vcc|heyaza|used/i.test(t)) out.toggles.push(rec);
    else out.tiles.push(rec);
  }
  return out;
}"""


async def _dump(page, label: str) -> dict:
    data = await page.evaluate(_DUMP_CONTROLS_JS)
    data["label"] = label
    data["url_path"] = re.sub(r"\?.*$", "", page.url)[-80:]
    return data


async def _click_innermost_text(page, pattern: str) -> bool:
    return bool(
        await page.evaluate(
            """(pattern) => {
              const re = new RegExp(pattern, 'i');
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const c = Array.from(document.querySelectorAll('div,a,button,span,label,li'))
                .filter(n => re.test(norm(n.innerText)) &&
                  (n.offsetWidth || n.offsetHeight || n.getClientRects().length));
              c.sort((a, b) => a.innerText.length - b.innerText.length);
              if (!c[0]) return false;
              c[0].click();
              return true;
            }""",
            pattern,
        )
    )


async def _discover(session, portal) -> dict:
    report: dict = {
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "safety": {"proceed_clicked": False, "submitted": False},
        "steps": [],
        "errors": [],
    }
    bi = BasicInfoTestRunResult(success=False, stopped_at="start")
    page = await session.new_page()
    try:
        await _ensure_logged_in(page, session, portal, bi)
        report["session_reused"] = bi.session_reused
        await _open_motor_new_quotation(page)
        await page.wait_for_timeout(2500)
        report["steps"].append(await _dump(page, "after_new_quotation"))
        await page.screenshot(path=str(OUT_DIR / "vcc_01_tiles.png"))

        # Real navigation code (state-aware: toggles are switches, never double-click).
        from app.automation.fidelity.vcc_workflow import _navigate_buy_vcc

        await _navigate_buy_vcc(page, bi)
        report["navigation"] = [
            {"id": f.field_id, "status": f.status, "detail": f.detail}
            for f in bi.field_results
        ]
        await page.wait_for_timeout(1000)
        form = await _dump(page, "vcc_form_empty")
        report["steps"].append(form)
        report["individual_vcc_controls"] = await page.evaluate(
            """() => Array.from(document.querySelectorAll('input, select, textarea, button'))
              .filter(e => /UnregIndVcc/i.test(e.id || e.name || ''))
              .map(e => {
                const r = e.getBoundingClientRect();
                const l = e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]');
                return { tag: e.tagName, type: e.type || null, id: e.id, name: e.name,
                  label: l ? l.innerText.replace(/\s+/g, ' ').trim() : null,
                  visible: r.width > 0 && r.height > 0, select2: e.classList.contains('select2-hidden-accessible'),
                  readOnly: !!e.readOnly, className: (e.className || '').toString().slice(0, 100),
                  options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => o.text.trim()).slice(0, 20) : undefined };
              })"""
        )
        await page.screenshot(path=str(OUT_DIR / "vcc_03_form.png"), full_page=True)

        # Observe the Dubai-TCF conditional by choosing Dubai in Emirates To Register.
        emirate_css = "#UnregIndVcc_EmiratesToRegister"
        for c in []:
            if c["label"] and re.search(vsel.LABEL_EMIRATES_TO_REGISTER_RE, c["label"], re.I):
                emirate_css = "#" + c["id"] if c["id"] else None
        report["emirate_css"] = emirate_css
        if emirate_css:
            try:
                # select2: set the hidden select's value via jQuery and fire change
                await page.evaluate(
                    """(css) => {
                      const e = document.querySelector(css);
                      const opt = Array.from(e.options).find(o => o.text.trim() === 'Dubai');
                      if (!opt) return false;
                      if (window.jQuery) window.jQuery(e).val(opt.value).trigger('change');
                      else { e.value = opt.value; e.dispatchEvent(new Event('change', {bubbles: true})); }
                      return true;
                    }""",
                    emirate_css,
                )
                await page.wait_for_timeout(1500)
                report["steps"].append(await _dump(page, "after_select_dubai"))
                await page.screenshot(path=str(OUT_DIR / "vcc_04_dubai.png"), full_page=True)
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"select Dubai failed: {type(exc).__name__}: {exc}")

        # Observe the Emirates ID mask with a SYNTHETIC value (not submitted).
        eid_css = None
        for c in report.get("individual_vcc_controls", []):
            if c["id"] and re.search(r"EmiratesId", c["id"], re.I) and c["visible"]:
                eid_css = "#" + c["id"]
        for c in []:
            if c["label"] and re.search(vsel.LABEL_EMIRATES_ID_RE, c["label"], re.I):
                eid_css = "#" + c["id"] if c["id"] else None
        report["emirates_id_css"] = eid_css
        if eid_css:
            try:
                loc = page.locator(eid_css)
                before = await loc.input_value()
                await loc.click()
                await page.keyboard.type("784199912345671", delay=40)
                await page.wait_for_timeout(500)
                after = await loc.input_value()
                report["emirates_id_mask"] = {
                    "value_before": before,
                    "typed_digits": "784199912345671",
                    "value_after_typing_15_digits": after,
                }
                await loc.fill("")
                if await _modal_or_error_visible(page):
                    await _dismiss_ok_modals(page)
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"EID mask probe failed: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"{type(exc).__name__}: {exc}")
    return report


def main() -> None:
    portal = load_fidelity_portal_settings()
    if not portal.live_enabled or not portal.credentials_present:
        raise SystemExit("Live portal disabled or credentials missing")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "vcc_initial_form_discovery.json"

    async def _run():
        from dataclasses import replace

        foundation = FidelityBrowserFoundation()
        cfg = replace(
            foundation.browser_config,
            keep_open_until_closed=False,
            keep_open_ms=0,
            # --headless: no visible window (set via CLI flag)
            headless=True if "--headless" in sys.argv else foundation.browser_config.headless,
        )
        async with foundation.create_session(cfg) as session:
            report = await _discover(session, portal)
            path.write_text(
                json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            return report

    report = run_playwright_coroutine(_run)
    print("saved", path.name, "| errors:", report.get("errors"))


if __name__ == "__main__":
    main()
