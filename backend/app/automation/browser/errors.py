"""Safe error types for portal browser automation (no PII / secrets in messages)."""

from __future__ import annotations


class PortalAutomationError(Exception):
    """Base error for insurer portal automation failures."""

    def __init__(self, message: str, *, stage: str | None = None) -> None:
        self.stage = stage
        super().__init__(message)


class BrowserNotAvailableError(PortalAutomationError):
    """Playwright or Chromium is not installed / cannot launch."""


class PortalLoginError(PortalAutomationError):
    """Login failed or login controls could not be discovered safely."""


class PortalDiscoveryError(PortalAutomationError):
    """Required portal control could not be discovered without inventing selectors."""


class PortalTimeoutError(PortalAutomationError):
    """Navigation or action exceeded the configured timeout."""
