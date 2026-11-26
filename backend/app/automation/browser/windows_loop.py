"""Windows-safe Playwright execution helper.

Uvicorn/anyio on Windows often uses SelectorEventLoop, which cannot spawn
subprocesses (Playwright Chromium). Run Playwright work in a worker thread
with WindowsProactorEventLoopPolicy instead.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


def run_playwright_coroutine(factory: Callable[[], Awaitable[T]]) -> T:
    """
    Execute an async Playwright coroutine on a subprocess-capable event loop.

    Intended to be called from asyncio.to_thread / a worker thread.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    return asyncio.run(factory())
