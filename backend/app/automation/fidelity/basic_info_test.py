"""
Fidelity United portal test automation.

Authorized path: login → Renew Individual → Proceed → dismiss Mulem →
fill Basic Information → click wizard Next once → stop
(never Submit Quotation / Print / Pay).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.automation.browser.errors import PortalAutomationError, PortalLoginError
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession
from app.automation.fidelity import selectors as sel
from app.automation.fidelity.case_prep import (
    FidelityBasicInfoCaseValues,
    emirates_id_digits,
    emirates_id_mask_payload,
)
from app.automation.fidelity.credentials import FidelityPortalSettings

logger = logging.getLogger(__name__)

@dataclass
class FieldActionResult:
    field_id: str
    status: str  # filled | skipped | missing | error | observed
    detail: str | None = None


@dataclass
class BasicInfoTestRunResult:
    success: bool
    stopped_at: str
    playwright_launched: bool = True
    session_reused: bool = False
    session_saved: bool = False
    mulem_error_seen: bool = False
    mulem_dismissed: bool = False
    proceeded_to_quote: bool = False
    basic_info_reached: bool = False
    next_clicked: bool = False  # set True after authorized wizard Next
    submit_clicked: bool = False  # must remain False
    print_clicked: bool = False  # must remain False
    field_results: list[FieldActionResult] = field(default_factory=list)
    chassis_autofill_observed: dict[str, bool] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    portal_url: str | None = None

    def to_sanitized_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "stopped_at": self.stopped_at,
            "playwright_launched": self.playwright_launched,
            "session_reused": self.session_reused,
            "session_saved": self.session_saved,
            "mulem_error_seen": self.mulem_error_seen,
            "mulem_dismissed": self.mulem_dismissed,
            "proceeded_to_quote": self.proceeded_to_quote,
            "basic_info_reached": self.basic_info_reached,
            "next_clicked": self.next_clicked,
            "submit_clicked": self.submit_clicked,
            "print_clicked": self.print_clicked,
            "field_results": [
                {
                    "field_id": f.field_id,
                    "status": f.status,
                    "detail": f.detail,
                }
                for f in self.field_results
            ],
            "chassis_autofill_observed": self.chassis_autofill_observed,
            "missing_fields": list(self.missing_fields),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "portal_url": self.portal_url,
        }


def _record(
    result: BasicInfoTestRunResult,
    field_id: str,
    status: str,
    detail: str | None = None,
) -> None:
    result.field_results.append(
        FieldActionResult(field_id=field_id, status=status, detail=detail)
    )


async def _modal_or_error_visible(page: Any) -> bool:
    """True when a dialog / sweet-alert style overlay appears to be open."""
    try:
        return bool(
            await page.evaluate(
                """() => {
                  const texts = Array.from(document.querySelectorAll(
                    '.swal2-container, .sweet-alert, .sweet-overlay, .modal.show, .modal.in, [role=\"dialog\"], .jconfirm'
                  )).filter(el => {
                    const s = window.getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                  });
                  if (texts.length) return true;
                  const body = (document.body && document.body.innerText) || '';
                  return /cannot\\s+retriv?e\\s+data|mulem|error\\s*!/i.test(body);
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


async def _read_swal_message(page: Any) -> str | None:
    """Return visible SweetAlert / error modal title+text (operator-facing)."""
    try:
        raw = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const isVis = (el) => {
                if (!el) return false;
                const s = window.getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) {
                  return false;
                }
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              };
              // SweetAlert2
              const t2 = document.querySelector('#swal2-title, .swal2-title');
              const c2 = document.querySelector(
                '#swal2-content, .swal2-html-container, .swal2-content'
              );
              if (isVis(t2) || isVis(c2)) {
                return [norm(t2 && t2.innerText), norm(c2 && c2.innerText)]
                  .filter(Boolean).join(': ');
              }
              // SweetAlert v1 (Fidelity Error ! dialogs)
              const swal1 = document.querySelector('.sweet-alert');
              if (isVis(swal1)) {
                const h = swal1.querySelector('h2, .sa-title');
                const p = swal1.querySelector('p, .sa-text, .lead');
                const parts = [norm(h && h.innerText), norm(p && p.innerText)].filter(Boolean);
                if (parts.length) return parts.join(': ');
                // Fallback: full dialog text without the OK button label noise
                let full = norm(swal1.innerText);
                full = full.replace(/\\bOK\\b\\s*$/i, '').trim();
                return full;
              }
              const dlg = document.querySelector(
                '.modal.show .modal-body, .jconfirm-content, [role=\"dialog\"]'
              );
              if (isVis(dlg)) return norm(dlg.innerText).slice(0, 240);
              return '';
            }"""
        )
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    # Keep alert wording intact; only mask obvious EID-shaped tokens
    cleaned = re.sub(r"\b784[-\d]{10,}\b", "[EID]", str(raw))
    return cleaned.strip()[:240] or None


async def _js_click_visible_ok(page: Any) -> str | None:
    """
    Click a visible OK / confirm control via DOM click().

    Fidelity's Mulem dialog is SweetAlert v1 (`.sweet-alert button.confirm`).
    Playwright actionability often fails on the animated overlay; a native
    DOM click still fires the handler the operator uses when clicking OK.
    """
    try:
        return await page.evaluate(
            """() => {
              const isVisible = (el) => {
                if (!el) return false;
                const s = window.getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) {
                  return false;
                }
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              };
              const prefer = [
                '.sweet-alert.visible button.confirm',
                '.sweet-alert.showSweetAlert button.confirm',
                '.sweet-alert button.confirm',
                '.sweet-alert .confirm',
                'button.swal2-confirm',
                '.swal2-confirm',
                '.jconfirm-buttons button',
                '.modal.show .btn-primary',
                '.modal.in .btn-primary',
                '.modal.show button',
                '[role=\"dialog\"] button',
              ];
              for (const css of prefer) {
                const el = document.querySelector(css);
                if (!isVisible(el)) continue;
                const label = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').trim();
                if (!label || /^ok$/i.test(label) || /confirm/i.test(css)) {
                  el.click();
                  return css;
                }
              }
              const nodes = Array.from(
                document.querySelectorAll('button, a.btn, input[type=\"button\"], input[type=\"submit\"]')
              );
              for (const el of nodes) {
                if (!isVisible(el)) continue;
                const label = ((el.innerText || el.value || '') + '').trim();
                if (!/^ok$/i.test(label)) continue;
                el.click();
                return 'text=OK';
              }
              return null;
            }"""
        )
    except Exception:  # noqa: BLE001
        return None


async def _dismiss_ok_modals(page: Any) -> list[str]:
    """Dismiss OK only when an error/modal overlay is actually visible."""
    dismissed: list[str] = []
    for _ in range(6):
        if not await _modal_or_error_visible(page):
            break
        clicked = False

        # 1) DOM click — most reliable for SweetAlert v1 Mulem "Error !" OK
        hit = await _js_click_visible_ok(page)
        if hit:
            dismissed.append(f"js:{hit}")
            clicked = True
            await page.wait_for_timeout(500)
            continue

        # 2) Playwright locators (SweetAlert v1/v2 / Bootstrap / role)
        for css in (
            sel.SWEET_ALERT_V1_CONFIRM,
            ".sweet-alert button.confirm",
            ".sweet-alert .confirm",
            sel.SWAL2_CONFIRM,
            ".swal2-confirm",
            "button.swal2-confirm",
            ".jconfirm-buttons button",
            ".modal.show button.btn-primary",
            ".modal.show button",
            "[role='dialog'] button",
        ):
            try:
                group = page.locator(css)
                if not await group.count():
                    continue
                loc = group.first
                if not await loc.is_visible():
                    continue
                text = ((await loc.inner_text()) or "").strip()
                value = ""
                try:
                    value = ((await loc.get_attribute("value")) or "").strip()
                except Exception:  # noqa: BLE001
                    value = ""
                label = text or value
                allow = (
                    not label
                    or re.fullmatch(r"ok", label, re.I)
                    or "swal2" in css
                    or "confirm" in css
                )
                if not allow:
                    continue
                try:
                    await loc.click(timeout=2500)
                except Exception:  # noqa: BLE001
                    await loc.click(timeout=2500, force=True)
                dismissed.append(css)
                clicked = True
                await page.wait_for_timeout(500)
                break
            except Exception:  # noqa: BLE001
                continue
        if clicked:
            continue

        for pattern in (sel.MULEM_OK_RE, r"^ok$"):
            loc = page.get_by_role("button", name=re.compile(pattern, re.I))
            try:
                if await loc.count() and await loc.first.is_visible():
                    try:
                        await loc.first.click(timeout=2500)
                    except Exception:  # noqa: BLE001
                        await loc.first.click(timeout=2500, force=True)
                    dismissed.append(pattern)
                    clicked = True
                    await page.wait_for_timeout(500)
                    break
            except Exception:  # noqa: BLE001
                continue
        if not clicked:
            # Last resort: Escape often closes SweetAlert
            try:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(300)
                if not await _modal_or_error_visible(page):
                    dismissed.append("escape")
                    clicked = True
            except Exception:  # noqa: BLE001
                pass
        if not clicked:
            break
    return dismissed


async def _handle_step1_validation_modal(
    page: Any, result: BasicInfoTestRunResult
) -> str | None:
    """
    Capture and dismiss Step-1 SweetAlert. Returns sanitized message if any.

    Blocking portal validations (e.g. Invalid Emirates ID) must stop Proceed.
    """
    await page.wait_for_timeout(600)
    if not await _modal_or_error_visible(page):
        return None
    message = await _read_swal_message(page)
    await _dismiss_ok_modals(page)
    if message:
        _record(result, "step1.validation_modal", "observed", message)
    return message


async def _select_by_label(page: Any, css: str, label: str) -> bool:
    """
    Select a <select> option by visible label.

    Fidelity often uses Select2 on disabled native <select> elements
    (#PolAssrNation etc.). Playwright select_option then hangs until timeout —
    that used to abort Basic Info before Mobile/Email sticky fill.
    """
    locator = page.locator(css).first
    await locator.wait_for(state="attached", timeout=10000)
    target = (label or "").strip().casefold()
    if not target:
        return False

    try:
        state = await locator.evaluate(
            """(el) => ({
              disabled: !!el.disabled,
              value: el.value || '',
              selectedText: (el.selectedIndex >= 0 && el.options[el.selectedIndex]
                ? (el.options[el.selectedIndex].textContent || '')
                : '').trim(),
              options: Array.from(el.options || []).map(o => ({
                text: (o.textContent || '').trim(),
                value: o.value
              }))
            })"""
        )
    except Exception:  # noqa: BLE001
        return False

    selected = (state.get("selectedText") or "").strip()
    if selected and (
        selected.casefold() == target or target in selected.casefold()
    ):
        return True

    match_value = None
    for opt in state.get("options") or []:
        text = (opt.get("text") or "").strip()
        if text.casefold() == target or target in text.casefold():
            match_value = opt.get("value")
            break
    if match_value is None:
        return False

    async def _js_set(val: str) -> bool:
        try:
            return bool(
                await locator.evaluate(
                    """(el, val) => {
                      const wasDisabled = !!el.disabled;
                      if (wasDisabled) el.disabled = false;
                      el.value = val;
                      try {
                        if (window.jQuery) {
                          window.jQuery(el).val(val).trigger('change');
                        } else {
                          el.dispatchEvent(new Event('input', { bubbles: true }));
                          el.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                      } catch (e) {}
                      return String(el.value || '') === String(val || '');
                    }""",
                    val,
                )
            )
        except Exception:  # noqa: BLE001
            return False

    if state.get("disabled"):
        # Native control locked (Select2) — set value via JS; do not wait 30s.
        return await _js_set(str(match_value))

    try:
        await locator.select_option(value=str(match_value), timeout=5000)
        return True
    except Exception:  # noqa: BLE001
        try:
            await locator.select_option(label=label, timeout=3000)
            return True
        except Exception:  # noqa: BLE001
            return await _js_set(str(match_value))


async def _fill(page: Any, css: str, value: str) -> None:
    """
    Fill a text input without hanging on portal-locked controls.

    Assured Name (#assrnameinput) is often readonly after Mulem — Playwright
    fill() then waits ~30s. Skip when already set; JS-set when locked.
    """
    locator = page.locator(css).first
    await locator.wait_for(state="attached", timeout=10000)
    expected = " ".join(str(value).split()).strip()

    try:
        state = await locator.evaluate(
            """(el) => ({
              value: String(el.value || '').trim(),
              disabled: !!el.disabled,
              readOnly: !!el.readOnly,
            })"""
        )
    except Exception:  # noqa: BLE001
        state = {"value": "", "disabled": False, "readOnly": False}

    current = " ".join(str(state.get("value") or "").split()).strip()
    if current and (
        current == expected or current.casefold() == expected.casefold()
    ):
        return

    locked = bool(state.get("disabled") or state.get("readOnly"))
    if locked:
        await locator.evaluate(
            """(el, val) => {
              const wasReadOnly = !!el.readOnly;
              const wasDisabled = !!el.disabled;
              if (wasReadOnly) el.readOnly = false;
              if (wasDisabled) el.disabled = false;
              el.value = val;
              try {
                if (window.jQuery) {
                  window.jQuery(el).val(val).trigger('input').trigger('change');
                } else {
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  el.dispatchEvent(new Event('change', { bubbles: true }));
                }
              } catch (e) {}
              if (wasReadOnly) el.readOnly = true;
              if (wasDisabled) el.disabled = true;
            }""",
            expected,
        )
        return

    try:
        await locator.click(timeout=3000)
        await locator.fill("", timeout=5000)
        await locator.fill(expected, timeout=5000)
        await locator.evaluate(
            """(el) => {
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              el.blur();
            }"""
        )
    except Exception:  # noqa: BLE001
        # Last resort — do not burn another 30s
        await locator.evaluate(
            """(el, val) => {
              el.value = val;
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            expected,
        )


async def _input_value_len(page: Any, css: str) -> int:
    try:
        return int(
            await page.locator(css).first.evaluate(
                "(el) => el && el.value ? String(el.value).trim().length : 0"
            )
        )
    except Exception:  # noqa: BLE001
        return 0


_DUPLICATE_CHASSIS_TCF_RE = re.compile(
    r"chassis\s+number\s+and\s+tcf\s+number\s+already\s+exist"
    r"|already\s+exist\s+in\s+the\s+system"
    r"|contact\s+the\s+insurance\s+company\s+directly",
    re.I,
)


def _is_duplicate_chassis_tcf_message(message: str | None) -> bool:
    if not message:
        return False
    return bool(_DUPLICATE_CHASSIS_TCF_RE.search(message))


async def _pause_then_dismiss_ok(page: Any, *, pause_ms: int = 2000) -> list[str]:
    """Keep the alert visible briefly so it can be seen in Chromium, then click OK."""
    await page.wait_for_timeout(max(0, int(pause_ms)))
    return await _dismiss_ok_modals(page)


async def _record_duplicate_chassis_tcf_blocker(
    page: Any, result: BasicInfoTestRunResult, *, source: str
) -> bool:
    """
    If the chassis+TCF duplicate SweetAlert is visible, record a hard error,
    show it ~2s in Chromium, then click OK.
    Returns True when the blocker was observed.
    """
    if not await _modal_or_error_visible(page):
        return False
    msg = await _read_swal_message(page)
    if not _is_duplicate_chassis_tcf_message(msg):
        if msg:
            _record(result, f"portal.modal.{source}", "observed", msg)
            await _pause_then_dismiss_ok(page)
        return False
    detail = (msg or "chassis_tcf_already_exist")[:160]
    _record(result, "portal.duplicate_chassis_tcf", "error", f"{source}:{detail}")
    err = (
        "Portal blocked this case: chassis + TCF already exist in the system. "
        "Plan Details cannot be opened until Fidelity clears the existing record "
        "or a different authorized vehicle case is used."
    )
    if err not in result.errors:
        result.errors.append(err)
    await _pause_then_dismiss_ok(page)
    return True


async def _fill_and_verify(page: Any, css: str, value: str) -> bool:
    """
    Fill a visible text input and confirm the value stuck.

    Some Fidelity fields accept Playwright fill() briefly then clear on blur/mask
    validation — those must be typed and re-checked.
    """
    locator = page.locator(css).first
    await locator.wait_for(state="visible", timeout=10000)
    expected = " ".join(str(value).split()).strip()

    for attempt in range(2):
        await locator.click()
        await locator.fill("")
        # Prefer sequential typing so input masks keep digits.
        await locator.press_sequentially(expected, delay=25)
        await locator.evaluate(
            """(el) => {
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        await page.wait_for_timeout(150)
        await locator.press("Tab")
        await page.wait_for_timeout(250)
        current = ""
        try:
            current = str(
                await locator.evaluate("(el) => String(el.value || '').trim()")
            )
        except Exception:  # noqa: BLE001
            current = ""
        if current == expected or (
            expected.isdigit() and re.sub(r"\D", "", current) == expected
        ):
            return True
        # Fallback: native fill once more
        await locator.fill(expected)
        await locator.evaluate(
            """(el) => {
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              el.blur();
            }"""
        )
        await page.wait_for_timeout(200)
        try:
            current = str(
                await locator.evaluate("(el) => String(el.value || '').trim()")
            )
        except Exception:  # noqa: BLE001
            current = ""
        if current == expected or (
            expected.isdigit() and re.sub(r"\D", "", current) == expected
        ):
            return True
        logger.warning(
            sanitize_log_message(
                f"Fill did not stick for {css} attempt={attempt + 1} "
                f"expected_len={len(expected)} actual_len={len(current)}"
            )
        )
    return False


async def _force_set_value(page: Any, css: str, value: str) -> None:
    await page.evaluate(
        """({sel, val}) => {
          const el = document.querySelector(sel);
          if (!el) return;
          el.value = val;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
          el.blur();
        }""",
        {"sel": css, "val": value},
    )


async def _motor_menu_visible(page: Any, *, timeout_ms: int = 4000) -> bool:
    try:
        await page.locator(
            "a.has-arrow", has_text=re.compile(r"Motor", re.I)
        ).first.wait_for(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001
        return False


async def _perform_password_login(page: Any, portal: FidelityPortalSettings) -> None:
    assert portal.username and portal.password
    try:
        link = page.get_by_role("link", name=re.compile(sel.LOGIN_LINK_RE, re.I))
        if await link.count():
            await link.first.click()
    except Exception:  # noqa: BLE001
        pass
    await page.locator(sel.LOGIN_USER_ID).wait_for(state="visible", timeout=20000)
    await page.locator(sel.LOGIN_USER_ID).fill(portal.username)
    await page.locator(sel.LOGIN_PASSWORD_ID).fill(portal.password)
    await page.get_by_role(
        "button", name=re.compile(sel.LOGIN_SUBMIT_RE, re.I)
    ).last.click()
    if not await _motor_menu_visible(page, timeout_ms=25000):
        raise PortalLoginError(
            "Login did not reach Motor menu",
            stage="login",
        )
    logger.info("Fidelity password login completed (credentials not logged)")


def _home_url_file(session: BrowserSession) -> Path | None:
    """Sidecar next to the storage-state file holding the logged-in page address."""
    base = session.config.storage_state_save_path or session.config.storage_state_path
    if not base:
        return None
    path = Path(base)
    return path.with_name(path.stem + ".home.json")


def _load_home_url(session: BrowserSession) -> str | None:
    """
    The logged-in page address saved after the last password login.

    The portal keeps its session in cookies AND in tokenised page addresses
    (/IIRIS/<token>/…): the plain portal URL always shows the login screen, even for
    a valid session. Reopening the saved address with the saved cookies skips the
    password login (verified live, including after several minutes idle).
    """
    if not session.storage_state_loaded:
        return None
    path = _home_url_file(session)
    if path is None or not path.is_file():
        return None
    try:
        url = str(json.loads(path.read_text(encoding="utf-8")).get("url") or "")
    except Exception:  # noqa: BLE001
        return None
    return url if url.startswith("https://") else None


def _save_home_url(session: BrowserSession, url: str) -> None:
    path = _home_url_file(session)
    if path is None or not url.startswith("https://"):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"url": url, "saved_at": datetime.now(timezone.utc).isoformat()}
            ),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


async def _login_state(page: Any, timeout_ms: int = 8000) -> str | None:
    """
    Whichever shows first: 'app' (Motor menu, logged in) or 'login' (sign-in form/link).

    Returns as soon as one is visible instead of waiting a fixed time, so an expired
    session is detected in about a second rather than several.
    """
    waited = 0
    while waited < timeout_ms:
        try:
            motor = page.locator("a.has-arrow", has_text=re.compile(r"Motor", re.I))
            if await motor.count() and await motor.first.is_visible():
                return "app"
            if await page.locator(sel.LOGIN_USER_ID).count():
                return "login"
            if await page.get_by_role(
                "link", name=re.compile(sel.LOGIN_LINK_RE, re.I)
            ).count():
                return "login"
        except Exception:  # noqa: BLE001 — page still navigating
            pass
        await page.wait_for_timeout(200)
        waited += 200
    return None


async def _ensure_logged_in(
    page: Any,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    result: BasicInfoTestRunResult,
) -> None:
    """
    Reuse the saved session when it is still valid; otherwise do the password login.

    A saved session = Playwright storage_state (cookies) + the logged-in page address
    saved after the last password login. If it has expired the run falls back to the
    password login automatically and saves a fresh pair for the next run.
    """
    home_url = _load_home_url(session)
    await page.goto(
        home_url or portal.portal_url,
        wait_until="domcontentloaded",
        timeout=60000,
    )

    state = await _login_state(page, timeout_ms=8000)
    if session.storage_state_loaded and state == "app":
        result.session_reused = True
        _record(result, "auth.session", "skipped", "reused_storage_state")
        logger.info("Fidelity session reused from storage_state (no password login)")
        return

    if session.storage_state_loaded:
        result.warnings.append(
            "Saved portal session was present but expired or not logged in; "
            "performing password login."
        )
        _record(result, "auth.session", "observed", "storage_expired")
        if home_url:
            # We opened the saved address; the login form lives on the portal root.
            await page.goto(
                portal.portal_url, wait_until="domcontentloaded", timeout=60000
            )

    await _perform_password_login(page, portal)
    _record(result, "auth.login", "filled", "password")
    try:
        result.session_saved = await session.save_storage_state()
        if result.session_saved:
            _record(result, "auth.session", "filled", "storage_state_saved")
            # The address right after login is the reusable logged-in page.
            _save_home_url(session, page.url)
    except Exception as exc:  # noqa: BLE001
        result.warnings.append(
            f"Could not save portal session for reuse: {type(exc).__name__}"
        )


async def _new_quotation_locator(page: Any) -> Any:
    """Prefer role=link; fall back to visible text (submenu item may not be a link)."""
    link = page.get_by_role("link", name=re.compile(sel.NEW_QUOTATION_RE, re.I))
    try:
        if await link.count() > 0:
            return link.first
    except Exception:  # noqa: BLE001
        pass
    return page.get_by_text(re.compile(sel.NEW_QUOTATION_RE, re.I)).first


async def _open_motor_new_quotation(page: Any) -> None:
    """
    Motor → New Quotation with wait-for-submenu + one retry.

    Avoids the idle 30s hang when Motor is clicked but New Quotation is not ready.
    """
    motor = page.locator(
        "a.has-arrow", has_text=re.compile(sel.MOTOR_MENU_RE)
    ).first
    await motor.wait_for(state="visible", timeout=15000)

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            quote = await _new_quotation_locator(page)
            # Motor is a toggle: click it only when its submenu is closed, so a
            # retry never closes a menu that is already open.
            if not await quote.is_visible():
                await motor.click(timeout=10000)
            await quote.wait_for(state="visible", timeout=10000)
            await quote.click(timeout=10000)
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning(
                sanitize_log_message(
                    f"Motor→New Quotation attempt {attempt + 1} failed: "
                    f"{type(exc).__name__}"
                )
            )
            await page.wait_for_timeout(800)

    raise PortalAutomationError(
        "nav.new_quotation not found after Motor menu (submenu did not open "
        "or label/role mismatch)",
        stage="nav_new_quotation",
    ) from last_error


async def _navigate_renew_individual(page: Any) -> None:
    await _open_motor_new_quotation(page)
    await page.wait_for_timeout(2000)
    await page.evaluate(
        """() => {
          const t = Array.from(document.querySelectorAll('div,a,button,span'))
            .find(n => /^RENEW MY OWN VEHICLE INSURANCE$/i.test(
              (n.innerText||'').replace(/\\s+/g,' ').trim()
            ));
          if (t) t.click();
          const tile = document.getElementById('p-reg');
          if (tile && !(tile.className||'').includes('active')) tile.click();
        }"""
    )
    await page.wait_for_timeout(1500)
    # Individual only if not already active
    await page.evaluate(
        """() => {
          const ind = document.getElementById('opt-ind');
          if (ind && !(ind.className||'').includes('active')) ind.click();
        }"""
    )
    await page.locator(sel.EMIRATES_ID_STEP1).wait_for(state="visible", timeout=15000)


def _is_blocking_step1_validation(message: str | None) -> bool:
    if not message:
        return False
    return bool(
        re.search(
            r"invalid\s+emirates\s*id|emirates\s*id\s*required|invalid\s+dob|"
            r"date\s+of\s+birth|plate\s*(code|number)|tcf|required",
            message,
            re.I,
        )
    )


async def _emirates_id_digit_count(page: Any) -> int:
    """Count numeric digits currently in the masked Emirates ID input."""
    try:
        return int(
            await page.locator(sel.EMIRATES_ID_STEP1).evaluate(
                """(el) => {
                  const v = String(el.value || el.getAttribute('value') || '');
                  return (v.match(/\\d/g) || []).length;
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return 0


async def _emirates_id_field_digits(page: Any) -> str:
    """Return digits currently shown in the Emirates ID mask (no dashes)."""
    try:
        return str(
            await page.locator(sel.EMIRATES_ID_STEP1).evaluate(
                """(el) => {
                  const v = String(el.value || el.getAttribute('value') || '');
                  return (v.match(/\\d/g) || []).join('');
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return ""


async def _type_into_emirates_id_mask(page: Any, digits: str) -> None:
    """
    Enter Emirates ID into the portal's masked field (784-____-_______-_).

    The mask already owns the fixed leading 784-. Never type those three digits
    again — that produces garbage like 784-7841-9627157-6 instead of
    784-1962-7157624-9. Always type only the trailing 12 digits.
    """
    loc = page.locator(sel.EMIRATES_ID_STEP1)
    await loc.wait_for(state="visible", timeout=10000)

    to_type = emirates_id_mask_payload(digits)

    async def _clear_editable_type_trailing(payload: str) -> None:
        await loc.click()
        await page.wait_for_timeout(100)
        await loc.press("End")
        for _ in range(20):
            await loc.press("Backspace")
        await page.wait_for_timeout(80)

        # Caret after fixed 784- (never re-enter 784).
        await loc.evaluate(
            """(el) => {
              el.focus();
              const v = String(el.value || el.getAttribute('value') || '');
              let pos = 0;
              if (v.startsWith('784-')) {
                pos = 4;
              } else {
                let seen = 0;
                for (let i = 0; i < v.length; i++) {
                  if (/\\d/.test(v[i])) {
                    seen += 1;
                    if (seen === 3) {
                      pos = i + 1;
                      if (v[pos] === '-') pos += 1;
                      break;
                    }
                  }
                }
              }
              try { el.setSelectionRange(pos, pos); } catch (e) {}
            }"""
        )
        await page.wait_for_timeout(60)
        await loc.press_sequentially(payload, delay=55)
        await page.wait_for_timeout(220)
        await loc.evaluate(
            """(el) => {
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        await page.wait_for_timeout(120)
        await loc.press("Tab")
        await page.wait_for_timeout(350)

    await _clear_editable_type_trailing(to_type)

    field = await _emirates_id_field_digits(page)
    # Doubled prefix means we typed into the wrong caret position — retry once,
    # still with trailing-12 only (never the full 15).
    if field.startswith("784784") or (digits.startswith("784") and field != digits):
        await _clear_editable_type_trailing(to_type)


async def _eid_matches_expected(page: Any, expected_digits: str) -> bool:
    field_digits = await _emirates_id_field_digits(page)
    return len(field_digits) >= 15 and field_digits == expected_digits


async def _dismiss_premature_invalid_emirates_id(
    page: Any,
    result: BasicInfoTestRunResult,
    expected_digits: str,
    *,
    context: str,
) -> str | None:
    """
    Dismiss Step-1 SweetAlert.

    If the portal flashed Invalid Emirates ID while the mask already holds the
    expected 15 digits, treat it as premature mask validation and continue.
    Returns the modal message (if any) for callers that need other checks.
    """
    msg = await _handle_step1_validation_modal(page, result)
    if not msg:
        return None
    if re.search(r"invalid\s+emirates\s*id", msg, re.I):
        if await _eid_matches_expected(page, expected_digits):
            _record(
                result,
                "step1.emirates_id",
                "observed",
                f"premature_invalid_dismissed:{context}",
            )
            # Nudge the field so portal re-reads the completed mask.
            loc = page.locator(sel.EMIRATES_ID_STEP1)
            try:
                await loc.focus()
                await page.wait_for_timeout(100)
                await loc.press("Tab")
            except Exception:  # noqa: BLE001
                pass
            await page.wait_for_timeout(350)
            # Drain a possible second premature flash.
            again = await _handle_step1_validation_modal(page, result)
            if again and re.search(r"invalid\s+emirates\s*id", again, re.I):
                if await _eid_matches_expected(page, expected_digits):
                    _record(
                        result,
                        "step1.emirates_id",
                        "observed",
                        f"premature_invalid_dismissed_retry:{context}",
                    )
                    return None
                return again
            return None if not again else again
    return msg


async def _fill_emirates_id_with_retry(
    page: Any, eid: str, result: BasicInfoTestRunResult
) -> bool:
    """
    Fill masked Emirates ID by typing digits. Verify 15 digits landed.
    Returns False when portal still rejects / field stays incomplete.
    """
    digits = emirates_id_digits(eid)
    if not digits or len(digits) != 15:
        result.errors.append(
            "Emirates ID must contain exactly 15 digits for the portal mask."
        )
        _record(result, "step1.emirates_id", "error", "bad_length")
        return False

    await _type_into_emirates_id_mask(page, digits)
    count = await _emirates_id_digit_count(page)
    _record(
        result,
        "step1.emirates_id",
        "filled" if count >= 15 else "error",
        f"mask_typed digits_in_field={count}",
    )

    if count < 15:
        result.errors.append(
            "Emirates ID mask did not accept the typed digits "
            f"(only {count}/15 present). Refusing to Proceed."
        )
        return False

    msg = await _dismiss_premature_invalid_emirates_id(
        page, result, digits, context="after_fill"
    )
    if msg and re.search(r"invalid\s+emirates\s*id", msg, re.I):
        result.errors.append(
            "Portal rejected Emirates ID (Invalid Emirates ID). "
            "Correct it in review and re-run — refusing to Proceed."
        )
        return False
    return True


async def _fill_step1(page: Any, values: FidelityBasicInfoCaseValues, result: BasicInfoTestRunResult) -> None:
    assert values.place_step1 and values.plate_code and values.plate_number
    assert values.date_of_birth and values.emirates_id

    if await _select_by_label(page, sel.PLACE_OF_REG_STEP1, values.place_step1):
        _record(result, "step1.place_of_registration", "filled")
    else:
        _record(result, "step1.place_of_registration", "error", "option_not_found")
        result.errors.append("step1.place_of_registration option not found")
    await page.wait_for_timeout(800)
    await _handle_step1_validation_modal(page, result)

    if await _select_by_label(page, sel.PLATE_CODE_STEP1, values.plate_code):
        _record(result, "step1.plate_code", "filled")
    else:
        # some plate codes may need value match
        try:
            await page.locator(sel.PLATE_CODE_STEP1).select_option(value=values.plate_code)
            _record(result, "step1.plate_code", "filled", "by_value")
        except Exception:  # noqa: BLE001
            _record(result, "step1.plate_code", "error", "option_not_found")
            result.errors.append("step1.plate_code option not found")

    await _fill(page, sel.PLATE_NUMBER_STEP1, values.plate_number)
    _record(result, "step1.plate_number", "filled")
    await _handle_step1_validation_modal(page, result)

    await _force_set_value(page, sel.DOB_STEP1, values.date_of_birth)
    await _fill(page, sel.DOB_STEP1, values.date_of_birth)
    _record(result, "step1.date_of_birth", "filled")
    dob_msg = await _handle_step1_validation_modal(page, result)
    if _is_blocking_step1_validation(dob_msg) and dob_msg and re.search(
        r"dob|date\s+of\s+birth|invalid", dob_msg, re.I
    ):
        result.errors.append(f"Portal Step-1 validation blocked DOB: {dob_msg}")

    eid_ok = await _fill_emirates_id_with_retry(page, values.emirates_id, result)
    if not eid_ok:
        return

    if values.needs_dubai_tcf and values.dubai_tcf:
        tcf_loc = page.locator(sel.DUBAI_TCF_STEP1)
        try:
            if await tcf_loc.is_visible():
                await _fill(page, sel.DUBAI_TCF_STEP1, values.dubai_tcf)
                _record(result, "step1.dubai_tcf", "filled")
            else:
                _record(result, "step1.dubai_tcf", "skipped", "not_visible")
        except Exception:  # noqa: BLE001
            _record(result, "step1.dubai_tcf", "error", "not_visible")
    else:
        _record(result, "step1.dubai_tcf", "skipped", "not_required")

    # Clear any leftover modal before Proceed (ignore premature Invalid EID).
    expected_digits = emirates_id_digits(values.emirates_id) or ""
    final_msg = await _dismiss_premature_invalid_emirates_id(
        page, result, expected_digits, context="before_proceed"
    )
    if _is_blocking_step1_validation(final_msg):
        # Real Invalid EID with a complete matching mask was already cleared above.
        if not (
            final_msg
            and re.search(r"invalid\s+emirates\s*id", final_msg, re.I)
            and expected_digits
            and await _eid_matches_expected(page, expected_digits)
        ):
            result.errors.append(
                f"Portal Step-1 validation still open before Proceed: {final_msg}"
            )


async def _basic_info_markers_present(page: Any) -> dict[str, bool]:
    """Presence-only checks — no field values / PII."""
    markers = {
        "assured_name": sel.ASSURED_NAME,
        "mobile": sel.MOBILE,
        "chassis": sel.CHASSIS,
        "wizard_basic": "#divWizard-t-0",
    }
    found: dict[str, bool] = {}
    for key, css in markers.items():
        try:
            loc = page.locator(css)
            found[key] = bool(await loc.count()) and await loc.first.is_visible()
        except Exception:  # noqa: BLE001
            found[key] = False
    return found


async def _body_mentions_mulem(page: Any) -> bool:
    try:
        body = await page.inner_text("body")
    except Exception:  # noqa: BLE001
        return False
    return bool(
        re.search(sel.MULEM_ERROR_SNIPPET, body, re.I)
        or re.search(r"cannot\s+retriv?e\s+data", body, re.I)
    )


async def _click_proceed_to_quote(
    page: Any,
    result: BasicInfoTestRunResult,
    *,
    expected_emirates_id_digits: str | None = None,
) -> bool:
    """
    Click Proceed safely. Clear SweetAlert first; fall back to JS click.
    Returns False when a blocking validation modal prevents Proceed.
    """
    expected = expected_emirates_id_digits or ""

    async def _modal_blocks_proceed(message: str | None) -> bool:
        if not message or not _is_blocking_step1_validation(message):
            return False
        if (
            expected
            and re.search(r"invalid\s+emirates\s*id", message, re.I)
            and await _eid_matches_expected(page, expected)
        ):
            _record(
                result,
                "step1.emirates_id",
                "observed",
                "premature_invalid_dismissed:proceed",
            )
            return False
        return True

    # Drain any open OK modals (EID/DOB warnings) before clicking
    for _ in range(3):
        if not await _modal_or_error_visible(page):
            break
        msg = await _read_swal_message(page)
        await _dismiss_ok_modals(page)
        if await _modal_blocks_proceed(msg):
            result.errors.append(
                f"Refusing Proceed while validation modal is open: {msg}"
            )
            result.stopped_at = "step1_validation_blocked"
            return False
        await page.wait_for_timeout(300)

    async def _already_on_basic_info() -> bool:
        markers = await _basic_info_markers_present(page)
        return bool(
            markers.get("assured_name")
            or markers.get("mobile")
            or markers.get("chassis")
        )

    proceed = page.locator(sel.PROCEED_BUTTON)
    try:
        await proceed.first.scroll_into_view_if_needed(timeout=5000)
    except Exception:  # noqa: BLE001
        # Button may already be gone if navigation started.
        if await _already_on_basic_info():
            _record(result, "step1.proceed", "filled", "navigated_before_retry")
            return True

    try:
        await proceed.first.click(timeout=5000)
        return True
    except Exception:  # noqa: BLE001
        pass

    if await _already_on_basic_info():
        _record(result, "step1.proceed", "filled", "basic_info_after_click_race")
        return True

    if await _modal_or_error_visible(page):
        msg = await _read_swal_message(page)
        await _dismiss_ok_modals(page)
        if await _modal_blocks_proceed(msg):
            result.errors.append(
                "Proceed blocked by portal modal"
                + (f": {msg}" if msg else "")
            )
            result.stopped_at = "step1_validation_blocked"
            return False

    try:
        await proceed.first.click(force=True, timeout=5000)
        return True
    except Exception:  # noqa: BLE001
        if await _already_on_basic_info():
            _record(result, "step1.proceed", "filled", "basic_info_after_force_race")
            return True
        # Last resort: native DOM click (bypasses Playwright actionability)
        clicked = await page.evaluate(
            """() => {
              const b = document.querySelector('button.submit-btn');
              if (!b) return false;
              b.click();
              return true;
            }"""
        )
        if clicked:
            _record(result, "step1.proceed", "filled", "js_click")
            return True
        if await _already_on_basic_info():
            _record(result, "step1.proceed", "filled", "basic_info_after_js_miss")
            return True
        result.errors.append("Proceed to Quote button was not clickable")
        result.stopped_at = "step1_proceed_failed"
        return False


async def _proceed_and_dismiss_mulem(
    page: Any,
    result: BasicInfoTestRunResult,
    *,
    expected_emirates_id_digits: str | None = None,
    skip_click: bool = False,
    notice_pause_ms: int = 2000,
) -> None:
    # skip_click=True: the caller already clicked its own Proceed control (Buy → VCC
    # initial form); only the shared Mulem-dismiss / Basic Information wait runs.
    # Default (False) is the unchanged Renewal behaviour.
    if skip_click:
        ok = True
    else:
        try:
            ok = await _click_proceed_to_quote(
                page,
                result,
                expected_emirates_id_digits=expected_emirates_id_digits,
            )
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"Proceed click failed: {type(exc).__name__}")
            result.stopped_at = "step1_proceed_failed"
            return
    if not ok:
        return

    result.proceeded_to_quote = True
    if not any(f.field_id == "step1.proceed" for f in result.field_results):
        _record(result, "step1.proceed", "filled", "clicked")

    # Portal may take several seconds before Mulem modal and/or Basic Info appear.
    # Basic Info fields can render *behind* the Mulem OK dialog — never treat the
    # form as ready until the overlay is cleared (or dismiss clearly failed).
    deadline_ms = 25_000
    stepped = 0
    while stepped < deadline_ms:
        mulem_now = await _body_mentions_mulem(page)
        modal_now = await _modal_or_error_visible(page)
        if mulem_now or modal_now:
            if mulem_now and not result.mulem_error_seen:
                result.mulem_error_seen = True
                _record(result, "mulem_error", "observed", "expected_lookup_failure")
            # Show alert ~2s in Chromium, then click OK
            dismissed = await _pause_then_dismiss_ok(page, pause_ms=notice_pause_ms)
            if dismissed and not result.mulem_dismissed:
                result.mulem_dismissed = True
                _record(
                    result,
                    "mulem_dismiss",
                    "filled",
                    ",".join(dismissed[:3]),
                )

        markers = await _basic_info_markers_present(page)
        form_ready = bool(
            markers.get("assured_name")
            or markers.get("mobile")
            or markers.get("chassis")
        )
        still_blocked = await _modal_or_error_visible(page)
        if form_ready and not still_blocked:
            result.basic_info_reached = True
            result.stopped_at = "basic_information"
            _record(
                result,
                "wizard.basic_information",
                "observed",
                ",".join(k for k, v in markers.items() if v),
            )
            return
        if form_ready and still_blocked:
            # Keep dismissing; do not fill while OK is on screen.
            await _pause_then_dismiss_ok(page, pause_ms=notice_pause_ms)

        await page.wait_for_timeout(500)
        stepped += 500

    markers = await _basic_info_markers_present(page)
    _record(
        result,
        "wizard.basic_information",
        "missing",
        ",".join(f"{k}={int(v)}" for k, v in markers.items()),
    )
    # Non-PII page hint for debugging
    try:
        title = (await page.title())[:80]
        has_motor_policy = bool(
            re.search(r"motor\s*policy|basic\s*information", await page.inner_text("body"), re.I)
        )
        _record(
            result,
            "after_proceed.page",
            "observed",
            f"title_len={len(title)} motor_policy_text={has_motor_policy}",
        )
    except Exception:  # noqa: BLE001
        pass
    result.errors.append("Basic Information form not reached after Proceed")
    result.stopped_at = "after_proceed"


async def _fill_basic_info(page: Any, values: FidelityBasicInfoCaseValues, result: BasicInfoTestRunResult) -> None:
    assert values.mobile and values.email and values.nationality
    # gender_label is applied only when provided (Renewal always provides it via its
    # required-field check; Buy → VCC treats it as operator/OCR data).
    assert values.assured_name and values.date_of_birth
    assert values.chassis and values.years_without_claim_option

    # Contact sticky must still run if an earlier field errors/times out.
    try:
        await _fill_basic_info_core(page, values, result)
    finally:
        try:
            for attempt in range(2):
                # A late notice must not cover Mobile/Email.
                await _record_duplicate_chassis_tcf_blocker(
                    page, result, source="before_contact"
                )
                await _wait_basic_info_idle(page, timeout_ms=8_000)
                try:
                    await _fill_contact_fields_sticky(page, values, result)
                    break
                except Exception:  # noqa: BLE001
                    if attempt == 1:
                        raise
                    # A notice can appear mid-typing and cover the form: clear it,
                    # then retry once (the fill is idempotent).
                    result.warnings.append(
                        "Contact fill interrupted (likely a portal notice); retrying once."
                    )
                    await _record_duplicate_chassis_tcf_blocker(
                        page, result, source="contact_retry"
                    )
                    await page.wait_for_timeout(800)
        except Exception as exc:  # noqa: BLE001
            shown = None
            try:
                if await _modal_or_error_visible(page):
                    shown = (await _read_swal_message(page)) or "modal_open"
            except Exception:  # noqa: BLE001
                pass
            _record(
                result,
                "basic.contact_sticky",
                "error",
                f"{type(exc).__name__}" + (f" modal={shown[:100]}" if shown else ""),
            )
            result.errors.append(
                "basic.mobile/email sticky fill failed after Basic Info: "
                f"{type(exc).__name__}"
            )


async def _clear_late_notices(
    page: Any, result: BasicInfoTestRunResult, *, source: str, rounds: int = 3
) -> None:
    """
    Close portal notices that arrive late (e.g. "Unable To Retrieve AutoData
    Details"). The portal raises them from background requests, so their timing
    varies: sweep a few times with a short wait, clicking OK each time. A
    chassis + TCF duplicate is still recorded as a hard error.
    """
    for i in range(rounds):
        await page.wait_for_timeout(500)
        if not await _modal_or_error_visible(page):
            return
        await _record_duplicate_chassis_tcf_blocker(page, result, source=f"{source}_{i}")


async def _fill_basic_info_core(
    page: Any, values: FidelityBasicInfoCaseValues, result: BasicInfoTestRunResult
) -> None:
    # Mulem / SweetAlert may still cover the form after Proceed — clear before fill.
    if await _modal_or_error_visible(page) or await _body_mentions_mulem(page):
        if await _body_mentions_mulem(page) and not result.mulem_error_seen:
            result.mulem_error_seen = True
            _record(result, "mulem_error", "observed", "expected_lookup_failure")
        pre_msg = await _read_swal_message(page)
        dismissed = await _dismiss_ok_modals(page)
        if dismissed and not result.mulem_dismissed:
            result.mulem_dismissed = True
            _record(result, "mulem_dismiss", "filled", ",".join(dismissed[:3]))
        if _is_duplicate_chassis_tcf_message(pre_msg):
            _record(result, "portal.duplicate_chassis_tcf", "error", pre_msg)
            err = (
                "Portal blocked this case: chassis + TCF already exist in the system. "
                "Plan Details cannot be opened until Fidelity clears the existing record "
                "or a different authorized vehicle case is used."
            )
            if err not in result.errors:
                result.errors.append(err)
        if await _modal_or_error_visible(page):
            result.warnings.append(
                "Error/OK modal still visible before Basic Information fill; "
                "operator may need to click OK once."
            )

    # Mobile/Email are filled in finally (after DOB/chassis AJAX). Filling them
    # early lets the portal spinner refresh wipe the visible values before Next.
    try:
        if await _select_by_label(page, sel.NATIONALITY, values.nationality):
            _record(result, "basic.nationality", "filled")
        else:
            _record(result, "basic.nationality", "error", "option_not_found")
            result.errors.append("basic.nationality option not found")
            result.warnings.append(
                "Nationality option could not be matched; refusing to invent a country."
            )
    except Exception as exc:  # noqa: BLE001
        _record(result, "basic.nationality", "error", type(exc).__name__)
        result.errors.append(f"basic.nationality failed: {type(exc).__name__}")
        result.warnings.append(
            "Nationality select failed (often disabled Select2); continuing other fields."
        )

    try:
        await _fill(page, sel.ASSURED_NAME, values.assured_name)
        _record(result, "basic.assured_name", "filled")
    except Exception as exc:  # noqa: BLE001
        _record(result, "basic.assured_name", "error", type(exc).__name__)
        result.warnings.append(
            f"Assured Name fill skipped/failed ({type(exc).__name__}); "
            "portal may have locked the field after lookup."
        )

    if not values.gender_label:
        _record(result, "basic.gender", "skipped", "not_provided")
    else:
        gender = page.get_by_label(values.gender_label, exact=True)
        if await gender.count():
            await gender.first.check()
            _record(result, "basic.gender", "filled")
        else:
            # radios share id PolAssrSex — click by visible label text
            radio = page.locator("label", has_text=re.compile(rf"^{re.escape(values.gender_label)}$", re.I))
            if await radio.count():
                await radio.first.click()
                _record(result, "basic.gender", "filled", "by_label")
            else:
                _record(result, "basic.gender", "error", "control_not_found")
                result.errors.append("basic.gender control not found")

    await _force_set_value(page, sel.DOB_BASIC, values.date_of_birth)
    await _fill(page, sel.DOB_BASIC, values.date_of_birth)
    _record(result, "basic.date_of_birth", "filled")
    # DOB triggers age recalculation (spinner over Gender/Age) — wait it out.
    await _wait_basic_info_idle(page, timeout_ms=12_000)

    await _fill(page, sel.CHASSIS, values.chassis)
    _record(result, "basic.chassis", "filled")
    # Wait for portal chassis lookup / autofill (Mulem may still fail)
    await page.wait_for_timeout(3500)
    await _wait_basic_info_idle(page, timeout_ms=15_000)
    # The lookup can raise a notice (e.g. Buy: "No renewal policy Details Found.
    # Please proceed as New Quote."). Record + click OK so it cannot cover the form;
    # a chassis + TCF duplicate is recorded as a hard error.
    await _record_duplicate_chassis_tcf_blocker(page, result, source="after_chassis")
    await _clear_late_notices(page, result, source="after_chassis_late")

    async def _field_has_value(css: str) -> bool:
        try:
            return bool(
                await page.locator(css).evaluate(
                    """(el) => {
                      if (!el) return false;
                      if (el.tagName === 'SELECT') return !!(el.value && el.value.length);
                      return !!(el.value && String(el.value).trim().length);
                    }"""
                )
            )
        except Exception:  # noqa: BLE001
            return False

    autofill: dict[str, bool] = {
        "make": await _field_has_value(sel.VEHICLE_MAKE),
        "model": await _field_has_value(sel.VEHICLE_MODEL),
        "year": await _field_has_value(sel.VEHICLE_YEAR),
    }
    result.chassis_autofill_observed = dict(autofill)
    _record(
        result,
        "basic.chassis_autofill",
        "observed",
        f"make={autofill.get('make')} model={autofill.get('model')} year={autofill.get('year')}",
    )
    if not any(autofill.values()):
        result.warnings.append(
            "No vehicle autofill observed after chassis entry "
            "(expected when Mulem lookup failed)."
        )

    await _clear_late_notices(page, result, source="before_make")
    # If autofill left Make/Model empty, use verified OCR values only — never invent
    if not autofill["make"]:
        if values.vehicle_make:
            if await _select_by_label(page, sel.VEHICLE_MAKE, values.vehicle_make):
                _record(result, "basic.vehicle_make", "filled", "ocr_fallback")
                autofill["make"] = True
            else:
                _record(result, "basic.vehicle_make", "error", "ocr_option_not_found")
                result.errors.append(
                    "Vehicle Make empty after chassis; OCR Make did not match a portal option"
                )
                result.missing_fields.append("vehicle_make")
        else:
            _record(result, "basic.vehicle_make", "missing", "no_autofill_no_ocr")
            result.errors.append(
                "Vehicle Make empty after chassis and no OCR Make available"
            )
            result.missing_fields.append("vehicle_make")
    else:
        _record(result, "basic.vehicle_make", "skipped", "portal_autofill")

    await _clear_late_notices(page, result, source="before_model")
    if not autofill["model"]:
        if values.vehicle_model:
            if await _select_by_label(page, sel.VEHICLE_MODEL, values.vehicle_model):
                _record(result, "basic.vehicle_model", "filled", "ocr_fallback")
                autofill["model"] = True
            else:
                _record(result, "basic.vehicle_model", "error", "ocr_option_not_found")
                result.errors.append(
                    "Vehicle Model empty after chassis; OCR Model did not match a portal option"
                )
                result.missing_fields.append("vehicle_model")
        else:
            _record(result, "basic.vehicle_model", "missing", "no_autofill_no_ocr")
            result.errors.append(
                "Vehicle Model empty after chassis and no OCR Model available"
            )
            result.missing_fields.append("vehicle_model")
    else:
        _record(result, "basic.vehicle_model", "skipped", "portal_autofill")

    await _clear_late_notices(page, result, source="before_year")
    if not autofill["year"] and values.manufacturing_year:
        if await _select_by_label(page, sel.VEHICLE_YEAR, values.manufacturing_year):
            _record(result, "basic.vehicle_year", "filled", "ocr_fallback")
        else:
            _record(result, "basic.vehicle_year", "skipped", "ocr_option_not_matched")
            result.warnings.append(
                "Year of Make still empty; OCR year did not match a portal option "
                "(not forced)."
            )
    elif autofill["year"]:
        _record(result, "basic.vehicle_year", "skipped", "portal_autofill")

    await _clear_late_notices(page, result, source="before_years")
    if await _select_by_label(page, sel.YEARS_WITHOUT_CLAIM, values.years_without_claim_option):
        _record(result, "basic.years_without_claim", "filled")
    else:
        _record(result, "basic.years_without_claim", "error", "option_not_found")
        result.errors.append("basic.years_without_claim option not found")

    # Place of registration again if empty after Mulem
    if values.place_basic:
        try:
            current = await page.locator(sel.PLACE_OF_REG_BASIC).input_value()
        except Exception:  # noqa: BLE001
            current = ""
        if not (current or "").strip():
            if await _select_by_label(page, sel.PLACE_OF_REG_BASIC, values.place_basic):
                _record(result, "basic.place_of_registration", "filled", "refilled_after_mulem")
            else:
                _record(result, "basic.place_of_registration", "error", "option_not_found")
                result.errors.append("basic.place_of_registration option not found")
        else:
            _record(result, "basic.place_of_registration", "skipped", "already_set")

    # Preserve TCF / broker defaults — observe only
    try:
        tcf_len = await page.locator(sel.TCF_BASIC_READONLY).evaluate(
            "(el) => el && el.value ? String(el.value).length : 0"
        )
        _record(
            result,
            "basic.tcf_readonly",
            "observed",
            f"present={bool(tcf_len)}",
        )
    except Exception:  # noqa: BLE001
        _record(result, "basic.tcf_readonly", "skipped", "not_found")


async def _wait_basic_info_idle(page: Any, *, timeout_ms: int = 12_000) -> bool:
    """
    Wait until Fidelity's BlockUI / dimmed spinner overlay is gone.

    DOB age calc and chassis lookup show a spinner and can rebuild Insured
    Information (clearing Mobile/Email). Returns True if idle observed.
    """
    from app.automation.fidelity.plan_details_discovery import (  # noqa: PLC0415
        _portal_busy_overlay_visible,
    )

    stepped = 0
    saw_busy = False
    while stepped < timeout_ms:
        busy = await _portal_busy_overlay_visible(page)
        if busy:
            saw_busy = True
        elif saw_busy or stepped >= 800:
            # Brief settle after spinner disappears (or short quiet period).
            await page.wait_for_timeout(400)
            if not await _portal_busy_overlay_visible(page):
                return True
        await page.wait_for_timeout(400)
        stepped += 400
    return not await _portal_busy_overlay_visible(page)


def _contact_value_matches(current: str, expected: str) -> bool:
    expected_n = " ".join(str(expected).split()).strip()
    current_n = " ".join(str(current).split()).strip()
    if current_n == expected_n:
        return True
    expected_digits = re.sub(r"\D", "", expected_n)
    current_digits = re.sub(r"\D", "", current_n)
    return bool(expected_digits) and expected_digits == current_digits


async def _read_input_value(page: Any, css: str) -> str:
    try:
        return str(
            await page.locator(css).first.evaluate(
                "(el) => String(el.value || '').trim()"
            )
        )
    except Exception:  # noqa: BLE001
        return ""


async def _fill_contact_fields_sticky(
    page: Any,
    values: FidelityBasicInfoCaseValues,
    result: BasicInfoTestRunResult,
    *,
    stage: str = "after_fill",
) -> tuple[bool, bool]:
    """
    Type Mobile/Email after portal AJAX has settled, then confirm values stick.

    Matches manual operator behaviour: wait for spinner, type contact, then Next.
    Also syncs zero-size name= twins used by portal validation.
    """
    mobile = (values.mobile or "").strip()
    email = (values.email or "").strip()
    if not mobile or not email:
        result.errors.append("basic.contact missing authorized mobile/email values")
        return False, False

    await _wait_basic_info_idle(page, timeout_ms=8_000)

    mob_ok, mob_detail = await _fill_if_needed_and_verify(page, sel.MOBILE, mobile)
    mail_ok, mail_detail = await _fill_if_needed_and_verify(page, sel.EMAIL, email)

    # Portal may still fire a late refresh — wait, then re-check visible values.
    await page.wait_for_timeout(1200)
    await _wait_basic_info_idle(page, timeout_ms=6_000)

    mob_now = await _read_input_value(page, sel.MOBILE)
    mail_now = await _read_input_value(page, sel.EMAIL)
    if not _contact_value_matches(mob_now, mobile):
        result.warnings.append(
            f"Portal cleared Mobile after fill ({stage}); retyping once."
        )
        mob_ok, mob_detail = await _fill_if_needed_and_verify(page, sel.MOBILE, mobile)
        mob_now = await _read_input_value(page, sel.MOBILE)
        mob_ok = mob_ok and _contact_value_matches(mob_now, mobile)
    if not _contact_value_matches(mail_now, email):
        result.warnings.append(
            f"Portal cleared Email after fill ({stage}); retyping once."
        )
        mail_ok, mail_detail = await _fill_if_needed_and_verify(page, sel.EMAIL, email)
        mail_now = await _read_input_value(page, sel.EMAIL)
        mail_ok = mail_ok and _contact_value_matches(mail_now, email)

    mob_final = await _read_input_value(page, sel.MOBILE)
    mail_final = await _read_input_value(page, sel.EMAIL)
    mob_ok = bool(mob_ok and _contact_value_matches(mob_final, mobile))
    mail_ok = bool(mail_ok and _contact_value_matches(mail_final, email))

    if mob_ok:
        _record(result, f"basic.mobile_{stage}", "filled", mob_detail)
    else:
        _record(result, f"basic.mobile_{stage}", "error", mob_detail or "cleared_by_portal")
        result.errors.append(
            "basic.mobile did not remain filled after portal AJAX "
            "(value was cleared like the spinner refresh wipe)"
        )

    if mail_ok:
        _record(result, f"basic.email_{stage}", "filled", mail_detail)
    else:
        _record(result, f"basic.email_{stage}", "error", mail_detail or "cleared_by_portal")
        result.errors.append(
            "basic.email did not remain filled after portal AJAX "
            "(value was cleared like the spinner refresh wipe)"
        )

    if mob_ok and mail_ok:
        await _record_contact_dup_sync(
            page, result, mobile=mobile, email=email, stage=stage
        )
        # Final sticky check after dup sync (JS set should not clear primaries)
        await page.wait_for_timeout(300)
        if not _contact_value_matches(await _read_input_value(page, sel.MOBILE), mobile):
            result.warnings.append(f"Mobile empty after dup sync ({stage}); retyping.")
            await _fill_if_needed_and_verify(page, sel.MOBILE, mobile)
            await _record_contact_dup_sync(
                page, result, mobile=mobile, email=email, stage=f"{stage}_retry"
            )
        if not _contact_value_matches(await _read_input_value(page, sel.EMAIL), email):
            result.warnings.append(f"Email empty after dup sync ({stage}); retyping.")
            await _fill_if_needed_and_verify(page, sel.EMAIL, email)
            await _record_contact_dup_sync(
                page, result, mobile=mobile, email=email, stage=f"{stage}_retry"
            )

    return mob_ok, mail_ok


async def _record_contact_dup_sync(
    page: Any,
    result: BasicInfoTestRunResult,
    *,
    mobile: str,
    email: str,
    stage: str,
) -> dict[str, Any]:
    """Sync + record name= duplicate contact fields (see _sync_duplicate_contact_fields)."""
    try:
        sync = await _sync_duplicate_contact_fields(
            page, mobile=mobile, email=email
        )
        snap = _contact_fields_validation_snapshot(sync)
        _record(
            result,
            f"basic.contact_dup_sync_{stage}",
            "filled",
            (
                f"dup_mobile_len={snap['dup_mobile_len']} "
                f"dup_email_len={snap['dup_email_len']} "
                f"mobile_invalid={snap['mobile_still_invalid']} "
                f"email_invalid={snap['email_still_invalid']}"
            ),
        )
        if snap["dup_mobile_len"] == 0 or snap["dup_email_len"] == 0:
            result.warnings.append(
                f"Contact name-dup still empty after sync ({stage}); "
                "Next may show Mobile/Email mandatory."
            )
        if snap["mobile_still_invalid"] or snap["email_still_invalid"]:
            result.warnings.append(
                f"After contact sync ({stage}), jQuery Validate still lists "
                "mobile/email as invalid; Next may show mandatory alerts."
            )
        return sync
    except Exception as exc:  # noqa: BLE001
        _record(
            result,
            f"basic.contact_dup_sync_{stage}",
            "error",
            type(exc).__name__,
        )
        result.warnings.append(
            f"Contact duplicate-field sync failed ({stage}): {type(exc).__name__}"
        )
        return {}


async def _fill_if_needed_and_verify(page: Any, css: str, value: str) -> tuple[bool, str]:
    """Fill once only when empty/different; skip if already correct."""
    expected = " ".join(str(value).split()).strip()
    locator = page.locator(css).first
    await locator.wait_for(state="visible", timeout=10000)
    current = ""
    try:
        current = str(await locator.evaluate("(el) => String(el.value || '').trim()"))
    except Exception:  # noqa: BLE001
        current = ""
    expected_digits = re.sub(r"\D", "", expected)
    current_digits = re.sub(r"\D", "", current)
    already = current == expected or (
        bool(expected_digits)
        and expected_digits == current_digits
        and (expected.isdigit() or expected_digits == expected.replace(" ", ""))
    )
    if already:
        return True, f"already_set verified_len={len(current)}"
    ok = await _fill_and_verify(page, css, value)
    if ok:
        return True, f"verified_len={await _input_value_len(page, css)}"
    return False, "value_did_not_stick"


def _contact_fields_validation_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Pure helper for tests — summarize mobile/email + duplicate/validator state."""

    def _len(node: Any) -> int:
        if not isinstance(node, dict):
            return 0
        raw = node.get("valueLen", node.get("value_len", 0))
        try:
            return int(raw or 0)
        except (TypeError, ValueError):
            return 0

    invalid = list(payload.get("invalid_keys") or [])
    return {
        "primary_mobile_len": _len(payload.get("mobile")),
        "primary_email_len": _len(payload.get("email")),
        "dup_mobile_len": _len(payload.get("mobile_dup")),
        "dup_email_len": _len(payload.get("email_dup")),
        "invalid_keys": invalid,
        "mobile_still_invalid": "Policy.PolAssrMobile" in invalid,
        "email_still_invalid": "Policy.PolAssrEmail" in invalid,
    }


async def _sync_duplicate_contact_fields(
    page: Any, *, mobile: str, email: str
) -> dict[str, Any]:
    """
    Fidelity keeps zero-size duplicate inputs that share name= with the visible
    Mobile/Email fields (#EmailPolAssrMobile / #EmailPolAssrEmail).

    Portal Next walks required inputs by name= / data-val-required; empty twins
    cause "Mobile Number is mandatory" / "Email Id is mandatory" even when
    #PolAssrMob / #PolAssrMail show the correct values.
    """
    return await page.evaluate(
        """({ mobile, email, mobSel, mailSel, mobDup, mailDup }) => {
          const dump = (el) => {
            if (!el) return { present: false, valueLen: 0 };
            let validFn = null;
            try {
              if (window.jQuery && typeof window.jQuery(el).valid === 'function') {
                validFn = window.jQuery(el).valid();
              }
            } catch (e) {}
            return {
              present: true,
              id: el.id || null,
              name: el.name || null,
              valueLen: String(el.value || '').trim().length,
              validFn,
            };
          };
          const setOne = (el, val) => {
            if (!el) return;
            el.value = val;
            try {
              if (window.jQuery) {
                window.jQuery(el).val(val).trigger('input').trigger('change')
                  .trigger('focusout').trigger('blur');
              } else {
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new FocusEvent('focusout', { bubbles: true }));
              }
            } catch (e) {}
          };
          // Fill every same-name input (visible primary + zero-size twins).
          document.querySelectorAll('[name=\"Policy.PolAssrMobile\"]').forEach(
            (el) => setOne(el, mobile)
          );
          document.querySelectorAll('[name=\"Policy.PolAssrEmail\"]').forEach(
            (el) => setOne(el, email)
          );
          // Also hit known ids in case name= differs on a rebuild.
          setOne(document.querySelector(mobSel), mobile);
          setOne(document.querySelector(mailSel), email);
          setOne(document.querySelector(mobDup), mobile);
          setOne(document.querySelector(mailDup), email);
          const mobilePrimary = dump(document.querySelector(mobSel));
          const emailPrimary = dump(document.querySelector(mailSel));
          const mobileDup = dump(document.querySelector(mobDup));
          const emailDup = dump(document.querySelector(mailDup));
          let invalidKeys = [];
          try {
            if (window.jQuery) {
              const v = window.jQuery('form').first().data('validator');
              if (v && v.invalid) {
                if (mobilePrimary.valueLen && mobileDup.valueLen) {
                  delete v.invalid['Policy.PolAssrMobile'];
                }
                if (emailPrimary.valueLen && emailDup.valueLen) {
                  delete v.invalid['Policy.PolAssrEmail'];
                }
                invalidKeys = Object.keys(v.invalid);
              }
            }
          } catch (e) {}
          return {
            mobile: mobilePrimary,
            email: emailPrimary,
            mobile_dup: mobileDup,
            email_dup: emailDup,
            invalid_keys: invalidKeys,
            same_name_mobile_count: document.querySelectorAll(
              '[name=\"Policy.PolAssrMobile\"]'
            ).length,
            same_name_email_count: document.querySelectorAll(
              '[name=\"Policy.PolAssrEmail\"]'
            ).length,
          };
        }""",
        {
            "mobile": mobile,
            "email": email,
            "mobSel": sel.MOBILE,
            "mailSel": sel.EMAIL,
            "mobDup": sel.MOBILE_NAME_DUP,
            "mailDup": sel.EMAIL_NAME_DUP,
        },
    )


async def _click_wizard_next_after_basic_info(
    page: Any,
    result: BasicInfoTestRunResult,
    *,
    mobile: str | None = None,
    email: str | None = None,
) -> bool:
    """
    Click wizard Next once after Basic Information is filled.

    Reuses Plan Details discovery Next logic (alerts shown ~2s then OK).
    Never clicks Submit Quotation / Print / Pay.
    """
    # Re-type contact if portal spinner wiped Mobile/Email; sync name= twins.
    mob = (mobile or "").strip()
    mail = (email or "").strip()
    if mob and mail:
        await _wait_basic_info_idle(page, timeout_ms=6_000)
        mob_now = await _read_input_value(page, sel.MOBILE)
        mail_now = await _read_input_value(page, sel.EMAIL)
        if not _contact_value_matches(mob_now, mob):
            result.warnings.append(
                "Mobile empty or changed before Next; retyping after idle."
            )
            ok, detail = await _fill_if_needed_and_verify(page, sel.MOBILE, mob)
            _record(
                result,
                "basic.mobile_before_next",
                "filled" if ok else "error",
                detail,
            )
        if not _contact_value_matches(mail_now, mail):
            result.warnings.append(
                "Email empty or changed before Next; retyping after idle."
            )
            ok, detail = await _fill_if_needed_and_verify(page, sel.EMAIL, mail)
            _record(
                result,
                "basic.email_before_next",
                "filled" if ok else "error",
                detail,
            )
        await _record_contact_dup_sync(
            page, result, mobile=mob, email=mail, stage="before_next"
        )

    # Lazy import avoids circular import at module load
    from app.automation.fidelity.plan_details_discovery import (  # noqa: PLC0415
        PlanDetailsDiscoveryResult,
        _click_wizard_next_once,
    )

    proxy = PlanDetailsDiscoveryResult(
        success=False,
        stopped_at="basic_info_next",
    )
    try:
        ok = await _click_wizard_next_once(page, proxy)
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"Wizard Next failed: {type(exc).__name__}")
        return False

    result.next_clicked = bool(proxy.next_clicked)
    for msg in proxy.errors:
        if msg not in result.errors:
            result.errors.append(msg)
    for msg in proxy.warnings:
        if msg not in result.warnings:
            result.warnings.append(msg)
    for msg in proxy.basic_info_blockers:
        # Surface portal blockers in the API errors list for the UI
        detail = f"Portal blocker: {msg}"
        if detail not in result.errors:
            result.errors.append(detail)
    return bool(ok and proxy.next_clicked)


async def run_basic_info_test(
    *,
    session: BrowserSession,
    portal: FidelityPortalSettings,
    values: FidelityBasicInfoCaseValues,
) -> BasicInfoTestRunResult:
    """
    Execute portal test: Basic Information fill, then one wizard Next.

    Never submits, prints, or pays.
    """
    result = BasicInfoTestRunResult(
        success=False,
        stopped_at="start",
        portal_url=sanitize_url(portal.portal_url),
        missing_fields=list(values.missing_required),
    )
    if values.missing_required:
        result.errors.append("Required case fields missing; refusing to run portal fill")
        result.playwright_launched = False
        return result

    page = await session.new_page()
    try:
        await _ensure_logged_in(page, session, portal, result)
        result.stopped_at = "logged_in"

        await _navigate_renew_individual(page)
        result.stopped_at = "renew_individual"
        _record(result, "nav.renew_individual", "filled")

        try:
            await _fill_step1(page, values, result)
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"Step-1 fill failed: {type(exc).__name__}")
            result.stopped_at = "step1_fill_failed"
            return result
        result.stopped_at = "step1_filled"
        if result.errors:
            result.stopped_at = "step1_validation_blocked"
            result.success = False
            logger.info(
                sanitize_log_message(
                    "Fidelity basic-info test stopped before Proceed due to Step-1 validation"
                )
            )
            return result

        await _proceed_and_dismiss_mulem(
            page,
            result,
            expected_emirates_id_digits=emirates_id_digits(values.emirates_id),
        )
        if not result.basic_info_reached:
            result.success = False
            return result

        await _fill_basic_info(page, values, result)
        if result.errors:
            result.stopped_at = "basic_information_errors"
            result.success = False
            result.submit_clicked = False
            result.print_clicked = False
            return result

        result.stopped_at = "basic_information_filled"
        # Authorized: click wizard Next once (Plan Details). Never Submit/Print/Pay.
        next_ok = await _click_wizard_next_after_basic_info(
            page,
            result,
            mobile=values.mobile,
            email=values.email,
        )
        result.submit_clicked = False
        result.print_clicked = False
        if next_ok:
            result.stopped_at = "plan_details_after_next"
            _record(result, "wizard.next", "filled", "clicked_once")
        else:
            result.stopped_at = "next_blocked"
            _record(result, "wizard.next", "error", "blocked_or_failed")

        result.success = len(result.errors) == 0 and result.next_clicked and next_ok
        logger.info(
            sanitize_log_message(
                f"Fidelity portal test finished success={result.success} "
                f"mulem={result.mulem_error_seen} next={result.next_clicked} "
                f"stopped_at={result.stopped_at}"
            )
        )
        return result
    except PortalAutomationError as exc:
        result.errors.append(str(exc))
        result.stopped_at = exc.stage or result.stopped_at
        logger.warning(
            sanitize_log_message(f"Fidelity basic-info test portal error: {exc}")
        )
        return result
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"Unexpected automation failure: {type(exc).__name__}")
        logger.exception(
            sanitize_log_message(
                f"Fidelity basic-info test failed: {type(exc).__name__}"
            )
        )
        return result
