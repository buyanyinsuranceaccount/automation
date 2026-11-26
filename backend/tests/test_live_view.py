import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import live
from app.config import get_settings
from app.main import app

client = TestClient(app)


def _login_headers():
    s = get_settings()
    r = client.post("/api/auth/login", json={"username": s.app_username, "password": s.app_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_ticket_single_use_and_expiry():
    t = live.issue_ticket("u", "j", 30)
    got = live.consume_ticket(t)
    assert got and got.username == "u" and got.job_id == "j"
    assert live.consume_ticket(t) is None
    t2 = live.issue_ticket("u", "j", 0)
    time.sleep(0.01)
    assert live.consume_ticket(t2) is None
    assert live.consume_ticket("nope") is None


def test_origin_check():
    s = get_settings()
    assert live.origin_allowed(s.cors_origin_list[0], s)
    assert not live.origin_allowed("https://evil.example", s)
    assert not live.origin_allowed(None, s)


def test_ticket_requires_auth():
    assert client.post("/api/live/ticket", json={"job_id": "x"}).status_code == 401


def test_ticket_404_when_disabled():
    assert get_settings().live_view_enabled is False
    r = client.post("/api/live/ticket", json={"job_id": "x"}, headers=_login_headers())
    assert r.status_code == 404


def test_ws_rejected_when_disabled_or_bad_origin():
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/live/ws", headers={"origin": "https://evil.example"}):
            pass


def test_approval_flow():
    import asyncio

    from app.automation.fidelity import approvals
    from app.automation.fidelity.plan_details_discovery import is_plan_restriction_notice

    assert is_plan_restriction_notice("Warning: Only Tpl is applicable for Vehicle Age greater than 15")
    assert not is_plan_restriction_notice("Vehicle Modified is mandatory")

    async def run(decision):
        task = asyncio.create_task(approvals.wait_for_decision("k", "m", 5000))
        await asyncio.sleep(0.1)
        assert approvals.get_pending()["message"] == "m"
        assert approvals.resolve(decision)
        return await task

    assert asyncio.run(run("approve")) == "approve"
    assert asyncio.run(run("stop")) == "stop"
    assert approvals.get_pending() is None
    assert asyncio.run(approvals.wait_for_decision("k", "m", 100)) == "timeout"


def test_approval_endpoints_require_auth_and_404_when_idle():
    assert client.get("/api/live/approval").status_code == 401
    h = _login_headers()
    assert client.get("/api/live/approval", headers=h).json() == {"pending": None}
    assert client.post("/api/live/approval", json={"decision": "approve"}, headers=h).status_code == 404
