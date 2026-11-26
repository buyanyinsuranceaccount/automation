"""Operator approval gate for portal warnings that need a human decision.

The automation calls ``wait_for_decision`` and pauses; the operator answers from
the app (approve / stop). Single operator, one run at a time, so one pending
request is held in memory. Polling (not an asyncio.Event) keeps it safe no
matter which thread answers.
"""

import asyncio
import time
from typing import Any

_pending: dict[str, Any] | None = None


def get_pending() -> dict[str, Any] | None:
    return dict(_pending) if _pending and _pending.get("decision") is None else None


def resolve(decision: str) -> bool:
    """decision: 'approve' or 'stop'. Returns False if nothing is waiting."""
    if decision not in ("approve", "stop"):
        return False
    if _pending is None or _pending.get("decision") is not None:
        return False
    _pending["decision"] = decision
    return True


async def wait_for_decision(kind: str, message: str, timeout_ms: int) -> str:
    """Block until the operator answers. Returns 'approve', 'stop' or 'timeout'."""
    global _pending
    _pending = {"kind": kind, "message": message, "decision": None, "since": time.time()}
    mine = _pending
    deadline = time.monotonic() + timeout_ms / 1000
    try:
        while time.monotonic() < deadline:
            decision = mine.get("decision")
            if decision:
                return str(decision)
            await asyncio.sleep(0.5)
        return "timeout"
    finally:
        if _pending is mine:
            _pending = None
