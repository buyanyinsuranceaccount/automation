"""Phase 4B prep: Playwright foundation, discovery, login — mocked; no live portal."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.automation.browser.errors import PortalAutomationError, PortalDiscoveryError
from app.automation.browser.login import LoginCredentials, SecureLoginSupport
from app.automation.browser.sanitize import sanitize_log_message, sanitize_url
from app.automation.browser.session import BrowserSession, BrowserSessionConfig
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.discovery import FieldDiscoveryEngine
from app.automation.fidelity.navigation import (
    build_fidelity_navigation_plan,
    probe_stage_presence,
)
from app.automation.fidelity.runtime import FidelityBrowserFoundation
from app.automation.fidelity_united import FidelityUnitedAdapter
from app.automation.schemas import (
    FieldMappingDefinition,
    MappingSection,
    MappingVerification,
)
from app.config import get_settings
from app.review_schema import ReviewPayload


def test_sanitize_redacts_password_and_strips_url_query():
    assert "[REDACTED]" in sanitize_log_message("password=super-secret-value")
    assert "token" not in sanitize_url("https://insure.example/login?token=abc#frag")
    assert sanitize_url("https://insure.example/path?x=1") == "https://insure.example/path"


def test_browser_config_loads_storage_state_only_when_file_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    from app.automation.browser.session import browser_config_from_settings
    from app.config import Settings

    state_file = tmp_path / "fidelity_storage_state.json"
    settings = Settings(
        fidelity_portal_reuse_session=True,
        fidelity_portal_storage_state_path=state_file,
    )
    cfg_missing = browser_config_from_settings(settings)
    assert cfg_missing.storage_state_path is None
    assert cfg_missing.storage_state_save_path == str(state_file)

    state_file.write_text("{}", encoding="utf-8")
    cfg_present = browser_config_from_settings(settings)
    assert cfg_present.storage_state_path == str(state_file)

    settings_off = Settings(
        fidelity_portal_reuse_session=False,
        fidelity_portal_storage_state_path=state_file,
    )
    cfg_off = browser_config_from_settings(settings_off)
    assert cfg_off.storage_state_path is None
    assert cfg_off.storage_state_save_path is None


def test_fidelity_settings_placeholders(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_URL", "https://insure.fidelityunited.ae/")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "")
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    portal = load_fidelity_portal_settings()
    assert portal.portal_url.startswith("https://insure.fidelityunited.ae")
    assert portal.credentials_present is False
    assert portal.live_enabled is False
    assert portal.as_login_credentials() is None
    get_settings.cache_clear()


def test_fidelity_credentials_present_when_configured(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "portal-user")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "portal-pass")
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    portal = load_fidelity_portal_settings()
    assert portal.credentials_present is True
    creds = portal.as_login_credentials()
    assert creds is not None
    assert creds.username == "portal-user"
    assert "REDACTED" in repr(creds)
    assert portal.live_enabled is False
    get_settings.cache_clear()


def test_navigation_plan_has_confirmed_stages_unverified():
    plan = build_fidelity_navigation_plan()
    assert "login" in plan.stage_ids
    assert "submit_quotation" in plan.stage_ids
    assert "motor_quotation_pdf" in plan.stage_ids
    assert all(not s.verified for s in plan.stages)
    assert plan.unverified_stages()


def test_adapter_portal_url_from_settings_and_live_still_unimplemented(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(
        "FIDELITY_PORTAL_URL", "https://insure.fidelityunited.ae/custom"
    )
    get_settings.cache_clear()
    adapter = FidelityUnitedAdapter()
    assert adapter.portal_url == "https://insure.fidelityunited.ae/custom"
    assert adapter.browser_automation_implemented is False
    with pytest.raises(NotImplementedError, match="quotation submit"):
        adapter.execute_quotation(
            job_id="job-1",
            payload=ReviewPayload.model_validate(
                {
                    "customer": {},
                    "driving_licence": {},
                    "vehicle": {},
                    "additional": {},
                }
            ),
        )
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_foundation_blocks_live_portal_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    monkeypatch.setenv("FIDELITY_PORTAL_USERNAME", "u")
    monkeypatch.setenv("FIDELITY_PORTAL_PASSWORD", "p")
    get_settings.cache_clear()
    foundation = FidelityBrowserFoundation()
    assert foundation.foundation_ready is True
    assert foundation.live_allowed is False
    with pytest.raises(PortalAutomationError, match="LIVE_ENABLED"):
        await foundation.open_portal_for_discovery()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_secure_login_fills_discovered_labels_without_css():
    username_box = AsyncMock()
    username_box.is_visible = AsyncMock(return_value=True)
    username_box.fill = AsyncMock()
    password_box = AsyncMock()
    password_box.is_visible = AsyncMock(return_value=True)
    password_box.fill = AsyncMock()

    def get_by_label(label: str, exact: bool = False):
        loc = MagicMock()
        if "User" in label or label == "Username":
            loc.count = AsyncMock(return_value=1)
            loc.first = username_box
        elif "Password" in label:
            loc.count = AsyncMock(return_value=1)
            loc.first = password_box
        else:
            loc.count = AsyncMock(return_value=0)
            loc.first = MagicMock()
        return loc

    page = MagicMock()
    page.get_by_label = get_by_label
    page.get_by_role = MagicMock(
        return_value=MagicMock(count=AsyncMock(return_value=0))
    )

    result = await SecureLoginSupport().fill_credentials(
        page,
        LoginCredentials(username="agent", password="secret"),
        submit=False,
    )
    assert result.filled is True
    assert result.username_matched_label == "Username"
    assert result.password_matched_label == "Password"
    username_box.fill.assert_awaited_once_with("agent")
    password_box.fill.assert_awaited_once_with("secret")


@pytest.mark.asyncio
async def test_secure_login_refuses_when_labels_missing():
    page = MagicMock()
    empty = MagicMock()
    empty.count = AsyncMock(return_value=0)
    page.get_by_label = MagicMock(return_value=empty)

    with pytest.raises(PortalDiscoveryError, match="invent selectors"):
        await SecureLoginSupport().fill_credentials(
            page,
            LoginCredentials(username="agent", password="secret"),
        )


@pytest.mark.asyncio
async def test_field_discovery_matches_label_or_unmatched():
    engine = FieldDiscoveryEngine()
    definition = FieldMappingDefinition(
        mapping_id="fu.customer.assured_name",
        section=MappingSection.customer,
        case_field="vehicle.vehicle_owner",
        portal_field_intent="Assured name",
        verification=MappingVerification.requires_portal_verification,
    )

    matched_box = AsyncMock()
    matched_box.is_visible = AsyncMock(return_value=True)

    def get_by_label(name: str, exact: bool = False):
        loc = MagicMock()
        if "Assured" in name:
            loc.count = AsyncMock(return_value=1)
            loc.first = matched_box
        else:
            loc.count = AsyncMock(return_value=0)
            loc.first = MagicMock()
        return loc

    page = MagicMock()
    page.get_by_label = get_by_label
    page.get_by_role = MagicMock(
        return_value=MagicMock(count=AsyncMock(return_value=0))
    )

    found = await engine.discover_mapping(page, definition)
    assert found.match_kind == "label"
    assert found.matched_accessible_name is not None

    empty_page = MagicMock()
    empty_page.get_by_label = MagicMock(
        return_value=MagicMock(count=AsyncMock(return_value=0))
    )
    empty_page.get_by_role = MagicMock(
        return_value=MagicMock(count=AsyncMock(return_value=0))
    )
    missing = await engine.discover_mapping(empty_page, definition)
    assert missing.match_kind == "unmatched"
    assert missing.matched_accessible_name is None


@pytest.mark.asyncio
async def test_probe_stage_presence_read_only():
    hint = build_fidelity_navigation_plan().stages[1]  # motor
    button = AsyncMock()
    button.is_visible = AsyncMock(return_value=True)

    def get_by_role(role: str, name: str = "", exact: bool = False):
        loc = MagicMock()
        if role == "button" and "Motor" in name:
            loc.count = AsyncMock(return_value=1)
            loc.first = button
        else:
            loc.count = AsyncMock(return_value=0)
            loc.first = MagicMock()
        return loc

    page = MagicMock()
    page.get_by_role = get_by_role
    page.get_by_text = MagicMock(
        return_value=MagicMock(count=AsyncMock(return_value=0))
    )
    result = await probe_stage_presence(page, hint)
    assert result.found is True
    assert result.matched_name == "Motor"
    assert result.verified is False


@pytest.mark.asyncio
async def test_browser_session_open_close_mocked(monkeypatch: pytest.MonkeyPatch):
    fake_context = MagicMock()
    fake_context.set_default_timeout = MagicMock()
    fake_context.set_default_navigation_timeout = MagicMock()
    fake_context.close = AsyncMock()
    fake_context.new_page = AsyncMock(return_value=MagicMock())

    fake_browser = MagicMock()
    fake_browser.new_context = AsyncMock(return_value=fake_context)
    fake_browser.close = AsyncMock()

    fake_pw = MagicMock()
    fake_pw.chromium.launch = AsyncMock(return_value=fake_browser)
    fake_pw.stop = AsyncMock()

    class _PlaywrightCM:
        async def start(self):
            return fake_pw

    def _async_playwright():
        return _PlaywrightCM()

    import types
    import sys

    fake_async_api = types.ModuleType("playwright.async_api")
    fake_async_api.async_playwright = _async_playwright  # type: ignore[attr-defined]
    fake_playwright = types.ModuleType("playwright")
    fake_playwright.async_api = fake_async_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_playwright)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_async_api)

    session = BrowserSession(BrowserSessionConfig(headless=True, timeout_ms=1000))
    await session.open()
    page = await session.new_page()
    assert page is not None
    await session.close()
    fake_browser.close.assert_awaited()
    fake_pw.stop.assert_awaited()


def test_dry_run_validation_includes_foundation_notes_and_blocks_live(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("FIDELITY_PORTAL_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    adapter = FidelityUnitedAdapter()
    payload = ReviewPayload.model_validate(
        {
            "customer": {
                "name_en": "Sara",
                "emirates_id_number": "784-1",
                "date_of_birth": "1990-01-01",
                "nationality": "ARE",
            },
            "driving_licence": {"licence_number": "DL1"},
            "vehicle": {
                "plate_number": "1",
                "plate_code": "A",
                "chassis_number": "CHS",
                "vehicle_make": "Toyota",
                "vehicle_model": "Camry",
                "manufacturing_year": "2020",
                "traffic_file_number": "115003681",
                "vehicle_owner": "Sara Owner",
            },
            "additional": {
                "phone": "0500000000",
                "coverage_preference": "Motor Third Party Liability",
                "policyholder_type": "individual",
                "registration_region": "Dubai",
                "years_without_claim": "2",
                "vehicle_modifications": "no",
                "gender": "female",
            },
        }
    )
    result = adapter.validate_pre_submission(
        job_id="j1", payload=payload, review_confirmed=True
    )
    assert result.browser_automation_implemented is False
    assert result.ready_for_live_automation is False
    assert result.quotation is None
    assert any(
        "foundation" in w.lower() or "playwright" in w.lower() for w in result.warnings
    )
    assert any("selectors" in b.lower() or "playwright" in b.lower() for b in result.blockers)
    get_settings.cache_clear()
