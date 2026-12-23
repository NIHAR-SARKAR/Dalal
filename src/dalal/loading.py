"""Loads slow libraries in the background, so that the terminal can be used meanwhile.

The model and MCP libraries take seconds to import. One is loaded at a time: importing
libraries that share others from two threads at once is not safe.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import TypeVar

T = TypeVar("T")

_one_at_a_time = threading.Lock()


def in_background(work: Callable[[], T]) -> Future[T]:
    """Start `work` in a thread. Leaving the program does not wait for it."""
    future: Future[T] = Future()

    def run() -> None:
        with _one_at_a_time:
            try:
                future.set_result(work())
            except BaseException as exc:
                future.set_exception(exc)

    threading.Thread(target=run, name="dalal-loading", daemon=True).start()
    return future


async def finished(future: Future[T]) -> T:
    """Wait for the result. Whoever waits may be cancelled, and the work goes on."""
    return await asyncio.shield(asyncio.wrap_future(future))
