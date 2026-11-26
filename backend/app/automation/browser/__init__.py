"""Reusable Playwright browser/session foundation (Phase 4B prep)."""

from app.automation.browser.errors import (
    BrowserNotAvailableError,
    PortalAutomationError,
    PortalDiscoveryError,
    PortalLoginError,
    PortalTimeoutError,
)
from app.automation.browser.login import LoginCredentials, SecureLoginSupport
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession, BrowserSessionConfig

__all__ = [
    "BrowserNotAvailableError",
    "BrowserSession",
    "BrowserSessionConfig",
    "LoginCredentials",
    "PortalAutomationError",
    "PortalDiscoveryError",
    "PortalLoginError",
    "PortalTimeoutError",
    "SecureLoginSupport",
    "sanitize_log_message",
    "sanitize_url",
]
