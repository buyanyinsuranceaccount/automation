"""
Fidelity Phase 4B preparation runtime — foundation only.

Does not open the live portal unless explicitly asked AND live_enabled is true.
Live fill/submit remains blocked until selectors are verified.
"""

from __future__ import annotations

import logging

from app.automation.browser.errors import PortalAutomationError
from app.automation.browser.login import SecureLoginSupport
from app.automation.browser.sanitize import sanitize_log_message
from app.automation.browser.session import (
    BrowserSession,
    BrowserSessionConfig,
    browser_config_from_settings,
)
from app.automation.fidelity.credentials import (
    FidelityPortalSettings,
    load_fidelity_portal_settings,
)
from app.automation.fidelity.discovery import FieldDiscoveryEngine
from app.automation.fidelity.navigation import (
    FidelityNavigationPlan,
    build_fidelity_navigation_plan,
)
from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class FidelityBrowserFoundation:
    """
    Bundles session config, credentials presence, navigation plan, and discovery.

    Live portal navigation is intentionally gated.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.portal = load_fidelity_portal_settings(self.settings)
        self.browser_config = browser_config_from_settings(self.settings)
        self.navigation_plan: FidelityNavigationPlan = build_fidelity_navigation_plan()
        self.login_support = SecureLoginSupport()
        self.discovery = FieldDiscoveryEngine()

    @property
    def foundation_ready(self) -> bool:
        """Playwright session can be created; does not imply live automation."""
        return True

    @property
    def live_allowed(self) -> bool:
        return self.portal.live_enabled and self.portal.credentials_present

    def readiness_notes(self) -> list[str]:
        notes: list[str] = [
            "Playwright browser foundation is available for Fidelity Phase 4B.",
            "Basic Information test uses verified selectors; Submit/Print/Pay stay disabled.",
        ]
        if not self.portal.credentials_present:
            notes.append(
                "FIDELITY_PORTAL_USERNAME / FIDELITY_PORTAL_PASSWORD are not configured."
            )
        if not self.portal.live_enabled:
            notes.append(
                "FIDELITY_PORTAL_LIVE_ENABLED is false (required until selectors verified)."
            )
        unverified = self.navigation_plan.unverified_stages()
        notes.append(
            f"{len(unverified)} navigation stage(s) await portal verification "
            "(accessible-name candidates only)."
        )
        return notes

    def create_session(
        self,
        config: BrowserSessionConfig | None = None,
    ) -> BrowserSession:
        return BrowserSession(config or self.browser_config)

    async def open_portal_for_discovery(self) -> BrowserSession:
        """
        Open a browser and navigate to the configured portal URL.

        Blocked while live_enabled is false so prep code cannot hit the portal
        accidentally. Call only after explicit operator authorization in later phases.
        """
        if not self.portal.live_enabled:
            raise PortalAutomationError(
                "Live portal access is disabled "
                "(FIDELITY_PORTAL_LIVE_ENABLED=false)",
                stage="gate",
            )
        if not self.portal.credentials_present:
            raise PortalAutomationError(
                "Fidelity portal credentials are not configured",
                stage="gate",
            )
        logger.warning(
            sanitize_log_message(
                "Opening Fidelity portal for authorized discovery "
                f"url={self.portal.portal_url}"
            )
        )
        session = self.create_session()
        await session.open()
        page = await session.new_page()
        await session.goto(page, self.portal.portal_url)
        return session
