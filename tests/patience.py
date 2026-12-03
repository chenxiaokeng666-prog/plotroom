"""How long a test waits for something that must happen, kept in one place.

A test that starts a daemon or a child process and then waits for it must not judge it by a short
wall-clock budget: on a loaded machine start-up and shutdown take several times longer, the budget
fires first, and the test fails on a daemon that was only slow. So the tests wait on the event that
matters, which is the daemon listening, the child exiting or the poll cycle finishing, and use
``HANG_GUARD`` only as the backstop for an event that never comes. A wait that fails after
``HANG_GUARD`` means a hang, never a slow machine.

``PLOTROOM_TEST_PATIENCE`` scales the guard for a runner slower than a developer machine.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from plotroom.app.serve import Daemon

HANG_GUARD = 60.0 * float(os.environ.get("PLOTROOM_TEST_PATIENCE", "1"))


def hang_guard() -> asyncio.Timeout:
    """``async with hang_guard():`` bounds a wait for an event that must come."""
    return asyncio.timeout(HANG_GUARD)


async def while_progressing[T](waited: Awaitable[T], progress: Callable[[], object]) -> T:
    """Wait for ``waited``, failing only when ``progress()`` stands still for a whole guard.

    For a wait that is work, not an event: a poll cycle or a run of judgments through a real
    ledger takes as much CPU as the machine gives it, so any one budget is wrong for some
    machine. A hang is the same value of ``progress()`` for ``HANG_GUARD`` seconds; a slow run
    keeps changing it.
    """
    task = asyncio.ensure_future(waited)
    mark = progress()
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=HANG_GUARD)
            if done:
                return task.result()
            if progress() == mark:
                pytest.fail(f"no progress for {HANG_GUARD:g} s")
            mark = progress()
    finally:
        if not task.done():
            task.cancel()


async def _ended(*tasks: asyncio.Task[Any]) -> None:
    """Cancel ``tasks`` and wait, for at most one guard, for them to finish."""
    for task in tasks:
        task.cancel()
    await asyncio.wait(tasks, timeout=HANG_GUARD)


async def start_daemon(daemon: Daemon) -> tuple[asyncio.Task[None], int]:
    """Run ``daemon`` and return its task and port once it listens.

    The wait ends when the daemon listens or when its task ends, whichever comes first, so a
    daemon that fails to start fails the test at once with its own error, and a slow start is
    never mistaken for a failed one.
    """
    task = asyncio.create_task(daemon.run())
    started = asyncio.create_task(daemon.wait_started())
    try:
        await asyncio.wait({task, started}, timeout=HANG_GUARD, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            task.result()
            pytest.fail("the daemon exited before it started serving")
        if not started.done():
            pytest.fail(f"the daemon was not listening within {HANG_GUARD:g} s")
        return task, started.result()
    except BaseException:
        await _ended(task, started)
        raise


async def stop_daemon(daemon: Daemon, task: asyncio.Task[None]) -> None:
    """Ask ``daemon`` to stop and wait for its run to end; a run that raised raises here.

    The run's own exception, a ``TimeoutError`` included, reaches the test unchanged; only a
    run that is still going after a whole guard is reported as a hang.
    """
    daemon.stop()
    try:
        done, _ = await asyncio.wait({task}, timeout=HANG_GUARD)
    except asyncio.CancelledError:  # the test was canceled: end the run before leaving
        await _ended(task)
        raise
    if not done:
        await _ended(task)
        pytest.fail(f"the daemon did not stop within {HANG_GUARD:g} s")
    task.result()
