"""
Secure login helpers using accessible-name discovery — no invented CSS selectors.

Callers supply label/role *candidates* (from confirmed UI text). If none match,
login fails with PortalDiscoveryError rather than guessing selectors.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Sequence

from app.automation.browser.errors import PortalDiscoveryError, PortalLoginError
from app.automation.browser.sanitize import sanitize_log_message

logger = logging.getLogger(__name__)

# Generic accessible-name candidates only — not insurer-specific CSS.
DEFAULT_USERNAME_LABELS: tuple[str, ...] = (
    "Username",
    "User Name",
    "Email",
    "User ID",
    "Login",
)
DEFAULT_PASSWORD_LABELS: tuple[str, ...] = ("Password",)
DEFAULT_SUBMIT_NAMES: tuple[str, ...] = ("Login", "Sign in", "Sign In", "Submit", "Log in")


@dataclass(frozen=True)
class LoginCredentials:
    username: str
    password: str

    def __repr__(self) -> str:
        return f"LoginCredentials(username={self.username!r}, password=[REDACTED])"


@dataclass(frozen=True)
class LoginDiscoveryResult:
    username_matched_label: str | None
    password_matched_label: str | None
    submit_matched_name: str | None
    filled: bool = False
    submitted: bool = False


class SecureLoginSupport:
    """Fill and optionally submit login controls discovered by accessible name."""

    def __init__(
        self,
        *,
        username_labels: Sequence[str] = DEFAULT_USERNAME_LABELS,
        password_labels: Sequence[str] = DEFAULT_PASSWORD_LABELS,
        submit_names: Sequence[str] = DEFAULT_SUBMIT_NAMES,
    ) -> None:
        self.username_labels = tuple(username_labels)
        self.password_labels = tuple(password_labels)
        self.submit_names = tuple(submit_names)

    async def _first_visible_by_label(self, page: Any, labels: Sequence[str]) -> tuple[Any, str] | None:
        for label in labels:
            locator = page.get_by_label(label, exact=False)
            try:
                count = await locator.count()
            except Exception:  # noqa: BLE001
                continue
            if count < 1:
                continue
            target = locator.first
            try:
                if await target.is_visible():
                    return target, label
            except Exception:  # noqa: BLE001
                continue
        return None

    async def _first_visible_button(self, page: Any, names: Sequence[str]) -> tuple[Any, str] | None:
        for name in names:
            locator = page.get_by_role("button", name=name, exact=False)
            try:
                count = await locator.count()
            except Exception:  # noqa: BLE001
                continue
            if count < 1:
                continue
            target = locator.first
            try:
                if await target.is_visible():
                    return target, name
            except Exception:  # noqa: BLE001
                continue
        return None

    async def discover_login_controls(self, page: Any) -> LoginDiscoveryResult:
        user = await self._first_visible_by_label(page, self.username_labels)
        pwd = await self._first_visible_by_label(page, self.password_labels)
        submit = await self._first_visible_button(page, self.submit_names)
        return LoginDiscoveryResult(
            username_matched_label=user[1] if user else None,
            password_matched_label=pwd[1] if pwd else None,
            submit_matched_name=submit[1] if submit else None,
        )

    async def fill_credentials(
        self,
        page: Any,
        credentials: LoginCredentials,
        *,
        submit: bool = False,
    ) -> LoginDiscoveryResult:
        if not credentials.username.strip() or not credentials.password:
            raise PortalLoginError("Portal credentials are incomplete", stage="login")

        user = await self._first_visible_by_label(page, self.username_labels)
        pwd = await self._first_visible_by_label(page, self.password_labels)
        if user is None or pwd is None:
            logger.warning(
                "Login controls not discovered username_found=%s password_found=%s",
                user is not None,
                pwd is not None,
            )
            raise PortalDiscoveryError(
                "Login fields could not be discovered by accessible name; "
                "refusing to invent selectors",
                stage="login",
            )

        try:
            await user[0].fill(credentials.username)
            await pwd[0].fill(credentials.password)
        except Exception as exc:  # noqa: BLE001
            raise PortalLoginError(
                sanitize_log_message(f"Failed to fill login fields: {type(exc).__name__}"),
                stage="login",
            ) from exc

        submit_match: tuple[Any, str] | None = None
        submitted = False
        if submit:
            submit_match = await self._first_visible_button(page, self.submit_names)
            if submit_match is None:
                raise PortalDiscoveryError(
                    "Login submit control could not be discovered by accessible name",
                    stage="login",
                )
            try:
                await submit_match[0].click()
                submitted = True
            except Exception as exc:  # noqa: BLE001
                raise PortalLoginError(
                    f"Login submit failed: {type(exc).__name__}",
                    stage="login",
                ) from exc

        logger.info(
            "Login fields filled username_label=%s password_label=%s submitted=%s",
            user[1],
            pwd[1],
            submitted,
        )
        return LoginDiscoveryResult(
            username_matched_label=user[1],
            password_matched_label=pwd[1],
            submit_matched_name=submit_match[1] if submit_match else None,
            filled=True,
            submitted=submitted,
        )
