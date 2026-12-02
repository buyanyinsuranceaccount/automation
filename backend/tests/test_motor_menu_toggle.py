"""Motor menu is a toggle: a retry must never close a submenu that is already open."""

import asyncio

import pytest

from app.automation.fidelity import basic_info_test as bit


class _Locator:
    def __init__(self, page, name):
        self.page, self.name = page, name

    @property
    def first(self):
        return self

    async def count(self):
        return 1

    async def is_visible(self):
        return self.name == "quote" and self.page.submenu_open

    async def wait_for(self, state=None, timeout=None):
        if self.name == "quote" and not self.page.submenu_open:
            raise TimeoutError("submenu not open")

    async def click(self, timeout=None):
        if self.name == "motor":
            self.page.motor_clicks += 1
            # Toggle: opening when closed, closing when open.
            self.page.submenu_open = not self.page.submenu_open
        elif self.name == "quote":
            self.page.quote_clicked = True


class _Page:
    def __init__(self, motor_slow_open=False):
        self.submenu_open = False
        self.motor_clicks = 0
        self.quote_clicked = False
        self.motor_slow_open = motor_slow_open

    def locator(self, css, **_kwargs):
        return _Locator(self, "motor")

    def get_by_role(self, *_a, **_k):
        return _Locator(self, "quote")

    def get_by_text(self, *_a, **_k):
        return _Locator(self, "quote")

    async def wait_for_timeout(self, _ms):
        return None


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def fast(_ms):
        return None

    monkeypatch.setattr(bit, "_new_quotation_locator", _quote_locator_for)


async def _quote_locator_for(page):
    return _Locator(page, "quote")


def test_normal_open_clicks_motor_once():
    page = _Page()
    asyncio.run(bit._open_motor_new_quotation(page))
    assert page.motor_clicks == 1
    assert page.quote_clicked is True


def test_slow_first_open_retry_does_not_close_the_open_menu():
    page = _Page(motor_slow_open=True)
    # First attempt: Motor clicked, submenu not yet visible -> wait times out.
    # Retry: submenu is open by then, so Motor must NOT be clicked again.
    original_wait = _Locator.wait_for
    attempts = {"n": 0}

    async def wait_for(self, state=None, timeout=None):
        if self.name == "quote":
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TimeoutError("first attempt: submenu slow")
            self.page.submenu_open = True  # opens late, before the retry
        return await original_wait(self, state=state, timeout=timeout)

    _Locator.wait_for = wait_for
    try:
        asyncio.run(bit._open_motor_new_quotation(page))
    finally:
        _Locator.wait_for = original_wait
    assert page.quote_clicked is True
    assert page.motor_clicks == 1  # retry did not toggle Motor closed again


def test_submenu_already_open_is_not_toggled_closed():
    page = _Page()
    page.submenu_open = True
    asyncio.run(bit._open_motor_new_quotation(page))
    assert page.motor_clicks == 0
    assert page.quote_clicked is True
