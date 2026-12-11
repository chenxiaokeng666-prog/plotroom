import asyncio
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from conftest import authenticated_client, tool_json
from fakes import FixedClock
from patience import hang_guard
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.runtime import ProjectRuntime
from plotroom.app.serve import Daemon
from plotroom.core.actions import Action
from plotroom.core.catalog import build_catalog
from plotroom.core.events import NewEvent
from plotroom.core.ledger import Ledger
from plotroom.core.unit_of_work import UnitOfWork
from test_daemon import bearer, make_config, run_daemon, stop


async def test_action_attempts_survive_restart_and_ticks_follow_clock(tmp_path: Path) -> None:
    clock = FixedClock()
    attempts: list[int] = []
    committed_attempts: list[bool] = []

    async def fail(action: Action) -> None:
        attempts.append(action.attempts + 1)
        committed = await ledger.pending_action()
        committed_attempts.append(committed == action)
        raise RuntimeError("fixture failure")

    async def open_runtime() -> tuple[SqliteStore, Ledger, ProjectRuntime]:
        store = SqliteStore("demo", tmp_path)
        await store.migrate()
        opened = Ledger(store, build_catalog(), clock)
        opened.start()
        return (
            store,
            opened,
            ProjectRuntime(
                opened, clock, tick_seconds=5, action_attempts=2, handlers={"fixture": fail}
            ),
        )

    async def enqueue(uow: UnitOfWork) -> str:
        cause = (await uow.append(NewEvent("core", "core.tick", "cause"))).event
        key = await uow.enqueue_action(cause, "fixture", {"try": 1})
        assert await uow.enqueue_action(cause, "fixture", {"try": 2}) == key
        return key

    store, ledger, runtime = await open_runtime()
    try:
        key = await ledger.run("system", enqueue)
        assert (action := await ledger.pending_action()) is not None
        assert action.payload == {"try": 1}
        clock.advance(4)
        assert not await runtime.tick_if_due()
        clock.advance(1)
        assert await runtime.tick_if_due()
        assert not await runtime.tick_if_due()
        clock.advance(5)
        assert await runtime.tick_if_due()
        assert await runtime.run_one_action()
    finally:
        await ledger.stop()
        await store.close()

    store, ledger, runtime = await open_runtime()
    try:
        assert await runtime.run_one_action()
        assert not await runtime.run_one_action()
        assert attempts == [1, 2]
        assert committed_attempts == [True, True]
        _, items, _, _ = await ledger.read_board("orchestrator")
        assert len(items) == 1
        assert items[0].subject_ref == key
        assert items[0].kind == "failed_action"
        assert (await ledger.execute("orchestrator", "ack", "ack", {"item": items[0].id})).result[
            "state"
        ] == "closed"
        assert not (await ledger.read_board("orchestrator"))[1]
        ticks = [
            event.upstream_id for event in await ledger.events_after(0) if event.kind == "core.tick"
        ]
        assert ticks == ["cause", "2026-11-22T12:00:05.000000Z", "2026-11-22T12:00:10.000000Z"]
    finally:
        await ledger.stop()
        await store.close()


async def test_failed_action_can_be_closed_through_the_daemon(tmp_path: Path) -> None:
    config = replace(make_config(tmp_path), action_attempts=1)
    daemon = Daemon(config)
    token = bearer(config)
    task, port = await run_daemon(daemon)

    async def enqueue(uow: UnitOfWork) -> str:
        cause = (await uow.append(NewEvent("core", "core.tick", "fixture-cause"))).event
        # The daemon has no handler for this fixture action.
        return await uow.enqueue_action(cause, "fixture", {"try": 1})

    try:
        async with authenticated_client(f"http://127.0.0.1:{port}/mcp", token) as client:
            initial = tool_json(await client.call_tool("next", {}))["data"]
            assert initial["items"] == []
            key = await daemon.ledgers["demo"].run("system", enqueue)
            ready = tool_json(
                await client.call_tool("wait", {"cursor": initial["cursor"], "timeout": 10})
            )["data"]
            items = tool_json(await client.call_tool("next", {}))["data"]["items"]
            assert len(items) == 1
            (item,) = items
            assert item == ready["item"]
            assert item["kind"] == "failed_action"
            assert item["subject_ref"] == key
            closed = tool_json(
                await client.call_tool(
                    "ack", {"item": item["id"], "request_id": "close-failed-action"}
                )
            )["data"]
            assert closed["state"] == "closed"
            assert closed["changed"] is True
            assert tool_json(await client.call_tool("next", {}))["data"]["items"] == []
    finally:
        await stop(daemon, task)


async def test_interrupted_final_attempt_can_deliver_after_restart(tmp_path: Path) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    clock = FixedClock()
    ledger = Ledger(store, build_catalog(), clock)
    ledger.start()
    entered = asyncio.Event()
    delivered: list[str] = []

    async def enqueue(uow: UnitOfWork) -> str:
        cause = (await uow.append(NewEvent("core", "core.tick", "cause"))).event
        return await uow.enqueue_action(cause, "fixture", {})

    async def interrupted(action: Action) -> None:
        entered.set()
        await asyncio.Future[None]()

    async def deliver(action: Action) -> None:
        delivered.append(action.key)

    try:
        key = await ledger.run("system", enqueue)
        runtime = ProjectRuntime(
            ledger,
            clock,
            tick_seconds=5,
            action_attempts=1,
            handlers={"fixture": interrupted},
        )
        dispatch = asyncio.create_task(runtime.run_one_action())
        async with asyncio.timeout(2):
            await entered.wait()
        dispatch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await dispatch
        assert (action := await ledger.pending_action()) is not None
        assert action.attempts == 0
        await ledger.stop()
        ledger.start()
        assert not ledger.commit_signal.is_set()
        resumed = ProjectRuntime(
            ledger,
            clock,
            tick_seconds=5,
            action_attempts=1,
            handlers={"fixture": deliver},
        )
        assert await resumed.run_one_action()
        assert delivered == [key]
        assert await ledger.pending_action() is None
        assert not (await ledger.read_board("orchestrator"))[1]
    finally:
        await ledger.stop()
        await store.close()


async def test_a_tick_that_fails_once_does_not_stop_the_scheduled_ticks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One transient SQLite lock on a tick must not end the tick loop for the daemon's life."""
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(), clock)
    ledger.start()
    runtime = ProjectRuntime(ledger, clock, tick_seconds=1, action_attempts=2, retry_seconds=0)
    real_run = ledger.run
    failures = 0

    async def locked_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal failures
        if failures == 0:
            failures += 1
            raise sqlite3.OperationalError("database is locked")
        return await real_run(*args, **kwargs)

    ledger.run = locked_once  # type: ignore[method-assign]
    first = runtime.next_tick
    clock.advance(1)
    runtime.start()
    try:
        async with hang_guard():
            while runtime.next_tick == first:
                assert not runtime._tasks[0].done(), "the tick loop ended after one failed tick"  # pyright: ignore[reportPrivateUsage]
                await asyncio.sleep(0.01)
        assert failures == 1
        [failed] = [r for r in caplog.records if r.message.startswith("project background loop")]
        assert (failed.__dict__["loop"], failed.__dict__["error"]) == ("tick", "OperationalError")
        # Later ticks follow the schedule.
        second = runtime.next_tick
        clock.advance(1)
        async with hang_guard():
            while runtime.next_tick == second:
                assert not runtime._tasks[0].done()  # pyright: ignore[reportPrivateUsage]
                await asyncio.sleep(0.01)
    finally:
        await runtime.stop()
        await ledger.stop()
        await store.close()


async def test_an_action_round_that_fails_does_not_stop_the_action_loop(tmp_path: Path) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(), clock)
    ledger.start()
    runtime = ProjectRuntime(ledger, clock, tick_seconds=60, action_attempts=2, retry_seconds=0)
    rounds = 0
    again = asyncio.Event()

    async def round_once() -> bool:
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            raise sqlite3.OperationalError("database is locked")
        again.set()
        return False

    runtime.run_one_action = round_once  # type: ignore[method-assign]
    runtime.start()
    try:
        async with hang_guard():
            await again.wait()
    finally:
        await runtime.stop()
        await ledger.stop()
        await store.close()


async def test_an_input_that_raises_is_started_again(tmp_path: Path) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(), clock)
    ledger.start()
    calls = 0
    restarted = asyncio.Event()

    async def read() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("the source went away")
        restarted.set()
        await asyncio.Event().wait()

    runtime = ProjectRuntime(
        ledger, clock, tick_seconds=60, action_attempts=2, inputs=(read,), retry_seconds=0
    )
    runtime.start()
    try:
        async with hang_guard():
            await restarted.wait()
        assert calls == 2
    finally:
        await runtime.stop()
        await ledger.stop()
        await store.close()


async def test_a_loop_that_keeps_failing_backs_off_to_a_minute(tmp_path: Path) -> None:
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(), clock)
    runtime = ProjectRuntime(ledger, clock, tick_seconds=60, action_attempts=2)
    delays: list[float] = []

    async def record(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 8:
            raise asyncio.CancelledError

    async def broken() -> None:
        raise sqlite3.OperationalError("database is locked")

    runtime._sleep = record  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(asyncio.CancelledError):
            await runtime._supervised("action", broken)  # pyright: ignore[reportPrivateUsage]
        assert delays == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0, 60.0]
    finally:
        await store.close()
