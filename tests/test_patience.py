"""The waits of ``patience``: a daemon that fails or hangs fails the test, promptly and clearly."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import patience
from patience import start_daemon, stop_daemon, while_progressing
from plotroom.app.serve import Daemon
from test_daemon import make_config


@pytest.fixture
def short_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(patience, "HANG_GUARD", 0.05)


async def test_a_daemon_that_fails_to_start_fails_with_its_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(_self: Daemon) -> None:
        raise RuntimeError("the data directory is unusable")

    monkeypatch.setattr(Daemon, "run", fail)
    with pytest.raises(RuntimeError, match="data directory is unusable"):
        await start_daemon(Daemon(make_config(tmp_path)))


@pytest.mark.usefixtures("short_guard")
async def test_a_daemon_that_never_listens_fails_the_test_and_is_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[asyncio.Task[None]] = []

    async def hang(_self: Daemon) -> None:
        ran.append(asyncio.current_task() or pytest.fail("no task"))
        await asyncio.Event().wait()

    monkeypatch.setattr(Daemon, "run", hang)
    with pytest.raises(pytest.fail.Exception, match="not listening"):
        await start_daemon(Daemon(make_config(tmp_path)))
    assert ran[0].cancelled()


@pytest.mark.usefixtures("short_guard")
async def test_a_daemon_that_does_not_stop_fails_the_test_and_is_cleaned_up(
    tmp_path: Path,
) -> None:
    async def forever() -> None:
        await asyncio.Event().wait()

    task = asyncio.create_task(forever())
    with pytest.raises(pytest.fail.Exception, match="did not stop"):
        await stop_daemon(Daemon(make_config(tmp_path)), task)
    assert task.cancelled()


@pytest.mark.usefixtures("short_guard")
async def test_a_wait_that_keeps_progressing_outlasts_the_guard() -> None:
    done = asyncio.Event()
    steps = 0

    async def work() -> None:
        nonlocal steps
        loop = asyncio.get_running_loop()
        end = loop.time() + 5 * patience.HANG_GUARD
        while loop.time() < end:  # several guards long, and every turn is progress
            steps += 1
            await asyncio.sleep(0)
        done.set()

    worker = asyncio.create_task(work())
    await while_progressing(done.wait(), lambda: steps)
    await worker
    assert done.is_set()


@pytest.mark.usefixtures("short_guard")
async def test_a_wait_that_stops_progressing_fails_after_one_guard() -> None:
    waiting = asyncio.create_task(while_progressing(asyncio.Event().wait(), lambda: 0))
    with pytest.raises(pytest.fail.Exception, match="no progress"):
        await waiting


async def test_a_timeout_the_daemon_raises_is_not_reported_as_a_hang(tmp_path: Path) -> None:
    async def fail() -> None:
        raise TimeoutError("the daemon's own deadline")

    task = asyncio.create_task(fail())
    with pytest.raises(TimeoutError, match="own deadline"):
        await stop_daemon(Daemon(make_config(tmp_path)), task)


async def test_a_test_canceled_during_shutdown_ends_the_run_before_leaving(
    tmp_path: Path,
) -> None:
    ended = asyncio.Event()

    async def run() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    task = asyncio.create_task(run())
    stopping = asyncio.create_task(stop_daemon(Daemon(make_config(tmp_path)), task))
    await asyncio.sleep(0)  # let it start waiting
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert ended.is_set()
    assert task.cancelled()
