"""Late portal notices (e.g. "Unable To Retrieve AutoData Details") must be closed."""

import asyncio

from app.automation.fidelity import basic_info_test as bit
from app.automation.fidelity import plan_details_discovery as pdd
from app.automation.fidelity.basic_info_test import BasicInfoTestRunResult

AUTODATA = "Unable To Retrieve AutoData Details"
DUPLICATE = "Chassis number and TCF number already exist in the system"


class _Page:
    def __init__(self):
        self.waits = 0

    async def wait_for_timeout(self, _ms):
        self.waits += 1


def _result():
    return BasicInfoTestRunResult(success=False, stopped_at="start")


def _patch(monkeypatch, *, visible_on_calls, message):
    state = {"calls": 0, "dismissed": 0}

    async def modal_visible(page):
        state["calls"] += 1
        return state["calls"] in visible_on_calls and state["dismissed"] < len(visible_on_calls)

    async def read_msg(page):
        return message

    async def dismiss(page, **_):
        state["dismissed"] += 1
        return ["ok"]

    monkeypatch.setattr(bit, "_modal_or_error_visible", modal_visible)
    monkeypatch.setattr(bit, "_read_swal_message", read_msg)
    monkeypatch.setattr(bit, "_pause_then_dismiss_ok", dismiss)
    return state


def test_autodata_popup_showing_is_closed_with_ok(monkeypatch):
    state = _patch(monkeypatch, visible_on_calls={1, 2}, message=AUTODATA)
    page, result = _Page(), _result()
    asyncio.run(bit._clear_late_notices(page, result, source="t"))
    assert state["dismissed"] >= 1
    assert result.errors == []


def test_popup_arriving_between_steps_is_caught_by_the_next_sweep(monkeypatch):
    state = {"visible": False, "dismissed": 0}

    async def modal_visible(page):
        return state["visible"]

    async def read_msg(page):
        return AUTODATA

    async def dismiss(page, **_):
        state["visible"] = False
        state["dismissed"] += 1
        return ["ok"]

    monkeypatch.setattr(bit, "_modal_or_error_visible", modal_visible)
    monkeypatch.setattr(bit, "_read_swal_message", read_msg)
    monkeypatch.setattr(bit, "_pause_then_dismiss_ok", dismiss)
    page, result = _Page(), _result()

    asyncio.run(bit._clear_late_notices(page, result, source="before_make"))  # nothing yet
    assert state["dismissed"] == 0
    state["visible"] = True  # the late popup arrives between steps
    asyncio.run(bit._clear_late_notices(page, result, source="before_model"))
    assert state["dismissed"] == 1
    assert state["visible"] is False
    assert result.errors == []


def test_no_popup_means_no_clicks_and_no_long_wait(monkeypatch):
    state = _patch(monkeypatch, visible_on_calls=set(), message=AUTODATA)
    page, result = _Page(), _result()
    asyncio.run(bit._clear_late_notices(page, result, source="t"))
    assert state["dismissed"] == 0
    assert page.waits == 1  # one short wait, then returns


def test_duplicate_chassis_popup_is_still_a_hard_error(monkeypatch):
    _patch(monkeypatch, visible_on_calls={1, 2}, message=DUPLICATE)
    page, result = _Page(), _result()
    asyncio.run(bit._clear_late_notices(page, result, source="t"))
    assert any("chassis + TCF already exist" in e for e in result.errors)


def test_autodata_popup_is_a_notice_after_next(monkeypatch):
    assert pdd.is_plan_restriction_notice(AUTODATA) is True
    assert pdd.is_plan_restriction_notice("Unable to Fetch Vehicle Value From E-Data") is True
    assert pdd.is_plan_restriction_notice(DUPLICATE) is False
