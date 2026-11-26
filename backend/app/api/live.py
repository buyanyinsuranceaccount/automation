"""Live browser view: streams the server-side Chromium (x11vnc on localhost).

Auth never puts a login token in a URL. The client calls POST /api/live/ticket
with its normal bearer token, gets a short-lived single-use ticket bound to the
user and job, then opens the WebSocket and sends the ticket as its first message.
"""

import asyncio
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import get_current_username
from app.config import Settings, get_settings
from app.automation.fidelity import approvals
from app.db import get_db
from app.models import Job

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/live", tags=["live"])


@dataclass
class _Ticket:
    username: str
    job_id: str
    expires_at: float


_tickets: dict[str, _Ticket] = {}
_viewer_lock = asyncio.Lock()


class TicketRequest(BaseModel):
    job_id: str


class TicketOut(BaseModel):
    ticket: str
    expires_in: int


def _purge(now: float) -> None:
    for key in [k for k, t in _tickets.items() if t.expires_at <= now]:
        _tickets.pop(key, None)


def issue_ticket(username: str, job_id: str, ttl: int) -> str:
    now = time.monotonic()
    _purge(now)
    ticket = secrets.token_urlsafe(32)
    _tickets[ticket] = _Ticket(username, job_id, now + ttl)
    return ticket


def consume_ticket(value: str) -> _Ticket | None:
    """Single use: removed whether or not it is valid."""
    now = time.monotonic()
    _purge(now)
    found: _Ticket | None = None
    for key in list(_tickets):
        if hmac.compare_digest(key, value):
            found = _tickets.pop(key)
    if found is None or found.expires_at <= now:
        return None
    return found


def origin_allowed(origin: str | None, settings: Settings) -> bool:
    if not origin:
        return False
    parsed = urlparse(origin)
    normalized = f"{parsed.scheme}://{parsed.netloc}".lower()
    allowed = {o.rstrip("/").lower() for o in settings.cors_origin_list}
    return normalized in allowed


@router.post("/ticket", response_model=TicketOut)
def create_ticket(
    body: TicketRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    username: str = Depends(get_current_username),
) -> TicketOut:
    if not settings.live_view_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Live view is not enabled")
    if db.query(Job.id).filter(Job.id == body.job_id).first() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Job not found")
    ttl = settings.live_ticket_ttl_seconds
    return TicketOut(ticket=issue_ticket(username, body.job_id, ttl), expires_in=ttl)


@router.websocket("/ws")
async def live_ws(websocket: WebSocket) -> None:
    settings = get_settings()
    if not settings.live_view_enabled or not origin_allowed(
        websocket.headers.get("origin"), settings
    ):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        first = await asyncio.wait_for(websocket.receive_text(), timeout=10)
    except (asyncio.TimeoutError, WebSocketDisconnect):
        await websocket.close(code=1008)
        return
    except Exception:  # noqa: BLE001
        await websocket.close(code=1008)
        return
    ticket = consume_ticket(first.strip())
    if ticket is None:
        await websocket.close(code=1008)
        return
    if _viewer_lock.locked():
        await websocket.close(code=1013)
        return
    async with _viewer_lock:
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", settings.live_vnc_port)
        except OSError:
            logger.warning("Live view: VNC server not reachable")
            await websocket.close(code=1011)
            return

        async def ws_to_vnc() -> None:
            while True:
                data = await websocket.receive_bytes()
                writer.write(data)
                await writer.drain()

        async def vnc_to_ws() -> None:
            while True:
                data = await reader.read(65536)
                if not data:
                    return
                await websocket.send_bytes(data)

        tasks = [asyncio.create_task(ws_to_vnc()), asyncio.create_task(vnc_to_ws())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            writer.close()
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001
                pass


class ApprovalDecision(BaseModel):
    decision: str  # "approve" | "stop"


@router.get("/approval")
def get_approval(_user: str = Depends(get_current_username)) -> dict:
    """The run's pending operator decision, if any (polled by the app)."""
    return {"pending": approvals.get_pending()}


@router.post("/approval")
def post_approval(
    body: ApprovalDecision, _user: str = Depends(get_current_username)
) -> dict:
    if not approvals.resolve(body.decision):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Nothing is waiting for approval")
    return {"ok": True}
