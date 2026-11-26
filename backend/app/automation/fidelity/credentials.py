"""Fidelity portal credential loading — never log secrets or return them to APIs."""

from __future__ import annotations

from dataclasses import dataclass

from app.automation.browser.login import LoginCredentials
from app.automation.browser.sanitize import credentials_configured
from app.config import Settings, get_settings


@dataclass(frozen=True)
class FidelityPortalSettings:
    portal_url: str
    username: str | None
    password: str | None
    live_enabled: bool
    credentials_present: bool

    def as_login_credentials(self) -> LoginCredentials | None:
        if not self.credentials_present:
            return None
        assert self.username is not None and self.password is not None
        return LoginCredentials(username=self.username.strip(), password=self.password)


def load_fidelity_portal_settings(settings: Settings | None = None) -> FidelityPortalSettings:
    cfg = settings or get_settings()
    username = (cfg.fidelity_portal_username or "").strip() or None
    password = cfg.fidelity_portal_password or None
    if password is not None and not str(password).strip():
        password = None
    present = credentials_configured(username, password)
    return FidelityPortalSettings(
        portal_url=(cfg.fidelity_portal_url or "").strip()
        or "https://insure.fidelityunited.ae/",
        username=username,
        password=password,
        live_enabled=bool(cfg.fidelity_portal_live_enabled),
        credentials_present=present,
    )
