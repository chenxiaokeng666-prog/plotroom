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

import pytest

from plotroom.app.serve import Daemon

HANG_GUARD = 60.0 * float(os.environ.get("PLOTROOM_TEST_PATIENCE", "1"))


def hang_guard() -> asyncio.Timeout:
    """``async with hang_guard():`` bounds a wait for an event that must come."""
    return asyncio.timeout(HANG_GUARD)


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
        task.cancel()
        started.cancel()
        await asyncio.gather(task, started, return_exceptions=True)
        raise


async def stop_daemon(daemon: Daemon, task: asyncio.Task[None]) -> None:
    """Ask ``daemon`` to stop and wait for its run to end; a run that raised raises here."""
    daemon.stop()
    try:
        async with hang_guard():
            await asyncio.shield(task)
    except TimeoutError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail(f"the daemon did not stop within {HANG_GUARD:g} s")
