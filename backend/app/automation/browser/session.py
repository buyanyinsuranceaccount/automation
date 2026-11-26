"""Playwright browser session lifecycle with timeouts and sanitized logging."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.automation.browser.errors import (
    BrowserNotAvailableError,
    PortalAutomationError,
    PortalTimeoutError,
)
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BrowserSessionConfig:
    headless: bool = True
    timeout_ms: int = 30_000
    navigation_timeout_ms: int = 45_000
    slow_mo_ms: int = 0
    # Hold the window open after the run so operators can inspect (0 = immediate close)
    keep_open_ms: int = 0
    # Wait until the operator closes the Chromium window (overrides keep_open_ms)
    keep_open_until_closed: bool = False
    # Load cookies/localStorage from this file when it exists
    storage_state_path: str | None = None
    # After a fresh login, persist session here for the next run
    storage_state_save_path: str | None = None


class BrowserSession:
    """
    Async context manager around Playwright Chromium.

    Does not navigate to insurer portals by itself. Callers must pass URLs
    explicitly; live portal access is gated by insurer flags elsewhere.
    """

    def __init__(self, config: BrowserSessionConfig | None = None) -> None:
        self.config = config or BrowserSessionConfig()
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.storage_state_loaded: bool = False

    @property
    def context(self) -> Any:
        if self._context is None:
            raise PortalAutomationError("Browser session is not open", stage="session")
        return self._context

    async def __aenter__(self) -> BrowserSession:
        await self.open()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._maybe_keep_open()
        await self.close()

    async def _maybe_keep_open(self) -> None:
        """Pause before close when configured (useful with PLAYWRIGHT_HEADLESS=false)."""
        if self.config.headless:
            return
        if self.config.keep_open_until_closed:
            await self._wait_until_browser_closed_by_user()
            return
        ms = int(self.config.keep_open_ms or 0)
        if ms <= 0:
            return
        try:
            logger.info(
                "Keeping Playwright browser open for %sms before close (inspect portal)",
                ms,
            )
            await asyncio.sleep(ms / 1000.0)
        except Exception:  # noqa: BLE001
            pass

    async def _browser_appears_closed(self, browser: Any) -> bool:
        """True when Chromium disconnected or the operator closed all windows/pages."""
        try:
            if not browser.is_connected():
                return True
        except Exception:  # noqa: BLE001
            return True
        try:
            contexts = list(browser.contexts)
        except Exception:  # noqa: BLE001
            return True
        if not contexts:
            return True
        page_count = 0
        for ctx in contexts:
            try:
                page_count += len(ctx.pages)
            except Exception:  # noqa: BLE001
                return True
        # Closing the last Chromium window often leaves the process connected
        # briefly with zero pages — treat that as closed so the API can finish.
        return page_count == 0

    async def _wait_until_browser_closed_by_user(self) -> None:
        """
        Block until the operator closes the Chromium window.

        Also ends when all pages are gone (Windows often does not fire
        disconnect immediately) or after a safety timeout so the UI does not
        stay stuck on "Running portal test…".
        """
        browser = self._browser
        if browser is None:
            return
        logger.info(
            "Keeping Playwright browser open until you close the Chromium window"
        )
        disconnected = asyncio.Event()
        loop = asyncio.get_running_loop()

        def _on_disconnected() -> None:
            try:
                loop.call_soon_threadsafe(disconnected.set)
            except Exception:  # noqa: BLE001
                disconnected.set()

        try:
            browser.on("disconnected", _on_disconnected)
        except Exception:  # noqa: BLE001
            pass

        # Safety: never block the HTTP request forever if close is not detected
        max_wait_s = 30 * 60
        waited = 0.0
        try:
            while waited < max_wait_s:
                if disconnected.is_set() or await self._browser_appears_closed(browser):
                    break
                try:
                    await asyncio.wait_for(disconnected.wait(), timeout=0.5)
                    break
                except asyncio.TimeoutError:
                    waited += 0.5
                    continue
            else:
                logger.warning(
                    "Timed out waiting for Chromium close after %ss; finishing session",
                    int(max_wait_s),
                )
        except Exception:  # noqa: BLE001
            pass
        logger.info("Chromium window closed by operator; finishing session")

    async def open(self) -> None:
        if self._browser is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise BrowserNotAvailableError(
                "Playwright Python package is not installed",
                stage="launch",
            ) from exc

        try:
            self._playwright = await async_playwright().start()
            launch_kwargs: dict[str, Any] = {
                "headless": self.config.headless,
                "slow_mo": self.config.slow_mo_ms or 0,
            }
            # Headed runs: taller window so Fidelity forms (FileUpload, etc.) fit.
            if not self.config.headless:
                launch_kwargs["args"] = ["--window-size=1600,1200"]
            # Container deployments (e.g. Railway) run Chromium as root, which needs
            # --no-sandbox. Opt-in only; local runs are unaffected.
            if os.environ.get("CHROMIUM_NO_SANDBOX") == "1":
                launch_kwargs["args"] = [*launch_kwargs.get("args", []), "--no-sandbox", "--disable-dev-shm-usage"]
            self._browser = await self._playwright.chromium.launch(**launch_kwargs)
            context_kwargs: dict[str, Any] = {}
            if self.config.headless:
                context_kwargs["viewport"] = {"width": 1440, "height": 900}
            else:
                # Real window size (1600x1200); operator can drag-resize to see more.
                context_kwargs["no_viewport"] = True
            load_path = self.config.storage_state_path
            if load_path and Path(load_path).is_file():
                context_kwargs["storage_state"] = load_path
                self.storage_state_loaded = True
            try:
                self._context = await self._browser.new_context(**context_kwargs)
            except Exception:
                # Corrupt/expired storage state — start clean
                if "storage_state" in context_kwargs:
                    logger.warning(
                        "Stored portal session could not be loaded; starting fresh"
                    )
                    context_kwargs.pop("storage_state", None)
                    self.storage_state_loaded = False
                    self._context = await self._browser.new_context(**context_kwargs)
                else:
                    raise
            self._context.set_default_timeout(self.config.timeout_ms)
            self._context.set_default_navigation_timeout(
                self.config.navigation_timeout_ms
            )
            logger.info(
                "Playwright Chromium launched headless=%s timeout_ms=%s storage_loaded=%s",
                self.config.headless,
                self.config.timeout_ms,
                self.storage_state_loaded,
            )
        except BrowserNotAvailableError:
            raise
        except Exception as exc:  # noqa: BLE001 — map launch failures safely
            await self.close()
            raise BrowserNotAvailableError(
                f"Failed to launch Chromium: {type(exc).__name__}",
                stage="launch",
            ) from exc

    async def save_storage_state(self, path: str | None = None) -> bool:
        """Persist cookies/localStorage for session reuse. Returns True when saved."""
        target = path or self.config.storage_state_save_path
        if not target or self._context is None:
            return False
        out = Path(target)
        out.parent.mkdir(parents=True, exist_ok=True)
        await self._context.storage_state(path=str(out))
        logger.info("Portal session storage saved path=%s", out.name)
        return True

    async def close(self) -> None:
        errors: list[str] = []
        for label, closer in (
            ("context", self._context),
            ("browser", self._browser),
            ("playwright", self._playwright),
        ):
            if closer is None:
                continue
            try:
                if label == "playwright":
                    await closer.stop()
                else:
                    await closer.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{label}:{type(exc).__name__}")
        self._context = None
        self._browser = None
        self._playwright = None
        if errors:
            logger.warning(
                "Browser session close warnings: %s",
                sanitize_log_message(", ".join(errors)),
            )
        else:
            logger.info("Playwright browser session closed")

    async def new_page(self) -> Any:
        return await self.context.new_page()

    async def goto(self, page: Any, url: str, *, wait_until: str = "domcontentloaded") -> None:
        safe_url = sanitize_url(url)
        logger.info("Navigating to %s", safe_url)
        try:
            await page.goto(
                url,
                wait_until=wait_until,
                timeout=self.config.navigation_timeout_ms,
            )
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if "Timeout" in name:
                raise PortalTimeoutError(
                    f"Navigation timed out for {safe_url}",
                    stage="navigation",
                ) from exc
            raise PortalAutomationError(
                f"Navigation failed for {safe_url}: {name}",
                stage="navigation",
            ) from exc


def browser_config_from_settings(settings: Any) -> BrowserSessionConfig:
    reuse = bool(getattr(settings, "fidelity_portal_reuse_session", True))
    storage_file = None
    save_file = None
    try:
        storage_path = getattr(settings, "fidelity_storage_state_file", None)
        if storage_path is not None:
            save_file = str(storage_path)
            if reuse and Path(storage_path).is_file():
                storage_file = str(storage_path)
    except Exception:  # noqa: BLE001
        storage_file = None
        save_file = None
    return BrowserSessionConfig(
        # Live view runs Chromium headed on the virtual display (Xvfb).
        headless=bool(getattr(settings, "playwright_headless", True))
        and not bool(getattr(settings, "live_view_enabled", False)),
        timeout_ms=int(getattr(settings, "playwright_timeout_ms", 30_000)),
        navigation_timeout_ms=int(
            getattr(settings, "playwright_navigation_timeout_ms", 45_000)
        ),
        slow_mo_ms=int(getattr(settings, "playwright_slow_mo_ms", 0)),
        keep_open_ms=int(getattr(settings, "playwright_keep_open_ms", 0)),
        keep_open_until_closed=bool(
            getattr(settings, "playwright_keep_open_until_closed", False)
        ),
        storage_state_path=storage_file,
        storage_state_save_path=save_file if reuse else None,
    )
