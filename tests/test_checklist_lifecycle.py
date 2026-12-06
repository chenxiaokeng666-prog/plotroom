"""Checklist completion and archive behavior on the normal ledger path."""

import sqlite3
from pathlib import Path

import pytest

from fakes import FixedClock
from plotroom.core.checklists import CHECKLIST_EMPTY, propose_lane_archive
from plotroom.core.events import LedgerError, NewEvent
from plotroom.core.ledger import Ledger
from plotroom.core.triggers import TRIGGER_FIRED
from test_trigger_actions import REPO, TIMESTAMP, open_ledger, pull, runtime, trigger

LANE = "post-merge"
SHA = "a" * 40
STEPS = [
    {"step": "Inspect smoke", "owner": "desktop", "ref": "logs/smoke"},
    {"step": "Record evidence", "owner": "orchestrator", "ref": "tickets/result"},
]
DESTINATION = "new-lane"


async def prepare(ledger: Ledger, steps: list[dict[str, str]]) -> None:
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "start",
        {"lane": LANE, "worker": "desktop", "branch": "branch-1", "work_items": []},
    )
    await pull(ledger, 1, state="open")
    await ledger.execute(
        "worker:desktop",
        "lane_ready",
        "ready",
        {"lane": LANE, "pr": 1, "head_sha": SHA, "checklist": steps},
    )


async def archive_ids(ledger: Ledger, lane: str = LANE) -> list[str]:
    _, items, _, _ = await ledger.read_board("orchestrator")
    return [item.id for item in items if item.kind == "archive_lane" and item.subject_ref == lane]


async def start_destination(ledger: Ledger) -> None:
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "destination",
        {"lane": DESTINATION, "worker": "relay", "branch": "branch-2", "work_items": []},
    )


async def lane_snapshot(ledger: Ledger, lane_id: str, *, named: bool = True) -> dict[str, object]:
    board, *_ = await ledger.snapshot_summary(
        "orchestrator", checklist_lane=lane_id if named else None
    )
    return next(lane.render() for lane in board[3] if lane.id == lane_id)


async def test_move_the_last_step_and_close_it_while_destination_checklist_is_pending(
    tmp_path: Path,
) -> None:
    from plotroom.core.github import PULL_REQUESTS, ObservedPull, apply_pull_poll

    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await prepare(ledger, STEPS[:1])
        await start_destination(ledger)
        await pull(ledger, 1)
        runner = runtime(ledger, clock)
        clock.advance(24 * 3600)
        assert await runner.tick_if_due()
        _, items = await ledger.read_next("orchestrator", 0, 50, kind="checklist_reminder")
        [source_reminder] = items
        assert source_reminder.context["lane"] == LANE

        args = {"lane": LANE, "destination": DESTINATION, "step_id": 1}
        moved = await ledger.execute("orchestrator", "checklist_move", "move", args)
        follow_up_id = moved.result["follow_up_id"]
        assert follow_up_id
        assert moved.result["destination"] == DESTINATION
        replay = await ledger.execute("orchestrator", "checklist_move", "move", args)
        assert replay.replayed
        assert replay.result == moved.result
        events = await ledger.events_after(0, limit=250)
        [receipt] = [event for event in events if event.kind == "core.checklist_move"]
        assert receipt.lane_id == LANE
        assert receipt.fields["args"] == args
        [empty] = [event for event in events if event.kind == CHECKLIST_EMPTY]
        assert empty.fields["lane"] == LANE
        assert len(await archive_ids(ledger)) == 1
        source = await lane_snapshot(ledger, LANE)
        assert source["checklist"] == {
            "version": 1,
            "pr": 1,
            "head_sha": SHA,
            "state": "active",
            "steps": [{"id": 1, **STEPS[0], "completion_ref": f"follow_up:{follow_up_id}"}],
        }

        await pull(ledger, 2, state="open")
        ready = {"lane": DESTINATION, "pr": 2, "head_sha": SHA, "checklist": STEPS[1:]}
        await ledger.execute("worker:relay", "lane_ready", "destination-ready", ready)
        cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
        new_head = "b" * 40
        updated = ObservedPull(2, "branch-2", new_head, REPO, "open", TIMESTAMP, "fixture input")
        assert await ledger.run(
            "system", lambda uow: apply_pull_poll(uow, REPO, cursor, (updated,), TIMESTAMP)
        )
        await ledger.execute(
            "worker:relay", "lane_ready", "destination-next-head", {**ready, "head_sha": new_head}
        )
        destination = await lane_snapshot(ledger, DESTINATION)
        expected_step = {"id": follow_up_id, **STEPS[0], "completion_ref": None}
        assert destination["follow_up_steps"] == [expected_step]
        assert "follow_up_steps" not in await lane_snapshot(ledger, DESTINATION, named=False)
        with pytest.raises(LedgerError, match="Inspect smoke") as refusal:
            await ledger.execute("orchestrator", "lane_archive", "early", {"lane": DESTINATION})
        assert refusal.value.code == "conflict"

        clock.advance(24 * 3600 - 1)
        assert await runner.tick_if_due()
        _, items = await ledger.read_next("orchestrator", 0, 50, kind="checklist_reminder")
        assert not items
        clock.advance(60)
        assert await runner.tick_if_due()
        _, items = await ledger.read_next("orchestrator", 0, 50, kind="checklist_reminder")
        [destination_reminder] = items
        assert destination_reminder.context["lane"] == DESTINATION
        assert destination_reminder.context["steps"] == [{**STEPS[0], "follow_up_id": follow_up_id}]

        complete = {"lane": DESTINATION, "follow_up_id": follow_up_id}
        with pytest.raises(LedgerError) as forbidden:
            await ledger.execute("worker:desktop", "checklist_done", "wrong-lane", complete)
        assert forbidden.value.code == "forbidden"
        for selector in ({"step_id": 1}, {"step": STEPS[0]["step"]}):
            with pytest.raises(LedgerError, match="exactly one"):
                await ledger.execute("worker:relay", "checklist_done", "both", complete | selector)
        done = await ledger.execute("worker:relay", "checklist_done", "follow-up", complete)
        assert done.result == {**expected_step, "changed": True, "completion_ref": STEPS[0]["ref"]}
        repeated = await ledger.execute("worker:relay", "checklist_done", "repeated", complete)
        assert repeated.result == {**done.result, "changed": False}
        await ledger.execute("orchestrator", "lane_archive", "after", {"lane": DESTINATION})


@pytest.mark.parametrize("proposal", ["before-move", "after-move", "superseded"])
async def test_archive_proposal_waits_for_all_destination_follow_ups(
    tmp_path: Path, proposal: str
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS)
        await start_destination(ledger)
        await pull(ledger, 1)
        if proposal != "after-move":
            await ledger.run("system", lambda uow: propose_lane_archive(uow, DESTINATION))
            assert await archive_ids(ledger, DESTINATION)
        moved: list[str] = []
        for step_id in (1, 2):
            result = await ledger.execute(
                "orchestrator",
                "checklist_move",
                f"move-{step_id}",
                {"lane": LANE, "destination": DESTINATION, "step_id": step_id},
            )
            moved.append(result.result["follow_up_id"])
        if proposal == "after-move":
            await ledger.run("system", lambda uow: propose_lane_archive(uow, DESTINATION))
        assert await archive_ids(ledger, DESTINATION) == []

        if proposal == "superseded":
            await pull(ledger, 2, state="open")
            await ledger.execute(
                "worker:relay",
                "lane_ready",
                "ready-for-new-work",
                {"lane": DESTINATION, "pr": 2, "head_sha": SHA},
            )
        for follow_up_id in moved:
            await ledger.execute(
                "worker:relay",
                "checklist_done",
                follow_up_id,
                {"lane": DESTINATION, "follow_up_id": follow_up_id},
            )
            if follow_up_id == moved[0]:
                assert await archive_ids(ledger, DESTINATION) == []
        assert len(await archive_ids(ledger, DESTINATION)) == (0 if proposal == "superseded" else 1)


@pytest.mark.parametrize(
    "reason", ["pending", "archived-source", "archived-destination", "same", "closed", "worker"]
)
async def test_refused_move_leaves_no_follow_up_or_command_receipt(
    tmp_path: Path, reason: str
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS[:1])
        await start_destination(ledger)
        if reason not in {"pending", "archived-source"}:
            await pull(ledger, 1)
        if reason.startswith("archived-"):
            archived = LANE if reason == "archived-source" else DESTINATION
            await ledger.execute("orchestrator", "lane_archive", "end", {"lane": archived})
        if reason == "closed":
            await ledger.execute(
                "orchestrator", "checklist_done", "done", {"lane": LANE, "step_id": 1}
            )
        source = await lane_snapshot(ledger, LANE) if reason != "archived-source" else None
        role = "worker:desktop" if reason == "worker" else "orchestrator"
        destination = LANE if reason == "same" else DESTINATION
        args = {"lane": LANE, "destination": destination, "step": STEPS[0]["step"]}
        with pytest.raises(LedgerError) as refused:
            await ledger.execute(role, "checklist_move", "refused", args)
        assert refused.value.code == ("forbidden" if reason == "worker" else "conflict")
        if source is not None:
            assert await lane_snapshot(ledger, LANE) == source
        if reason != "archived-destination":
            assert "follow_up_steps" not in await lane_snapshot(ledger, DESTINATION)
        assert all(
            event.kind != "core.checklist_move" for event in await ledger.events_after(0, limit=250)
        )


async def test_completion_updates_only_the_selected_sqlite_step(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS)
        await pull(ledger, 1)
        database = tmp_path / "demo.db"
        with sqlite3.connect(database) as db:
            db.executescript("""
                CREATE TABLE step_writes (operation TEXT, step TEXT);
                CREATE TRIGGER step_deleted AFTER DELETE ON lane_checklist_steps BEGIN
                    INSERT INTO step_writes VALUES ('delete', OLD.step);
                END;
                CREATE TRIGGER step_inserted AFTER INSERT ON lane_checklist_steps BEGIN
                    INSERT INTO step_writes VALUES ('insert', NEW.step);
                END;
                CREATE TRIGGER step_updated AFTER UPDATE ON lane_checklist_steps BEGIN
                    INSERT INTO step_writes VALUES ('update', NEW.step);
                END;
            """)

        name = STEPS[0]["step"]
        stale = await ledger.run(
            "system", lambda uow: uow.set_checklist_step_completion(LANE, 2, name, "stale")
        )
        assert stale is False
        args = {"lane": LANE, "step": name, "ref": "fixture evidence"}
        await ledger.execute("worker:desktop", "checklist_done", "first", args)
        await ledger.execute("worker:desktop", "checklist_done", "repeat", args)

        with sqlite3.connect(database) as db:
            assert db.execute("SELECT operation, step FROM step_writes").fetchall() == [
                ("update", name)
            ]
            assert db.execute(
                "SELECT step, completion_ref FROM lane_checklist_steps ORDER BY position"
            ).fetchall() == [(name, "fixture evidence"), (STEPS[1]["step"], None)]


async def test_steps_guard_archive_and_share_the_proposal(tmp_path: Path) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await prepare(ledger, STEPS)
        first = {"lane": LANE, "step": STEPS[0]["step"], "ref": "fixture evidence"}
        with pytest.raises(LedgerError, match="no active checklist"):
            await ledger.execute("worker:desktop", "checklist_done", "before-merge", first)
        await pull(ledger, 1)
        assert await archive_ids(ledger) == []
        with pytest.raises(LedgerError, match=r"Inspect smoke.*Record evidence") as refusal:
            await ledger.execute("orchestrator", "lane_archive", "approved", {"lane": LANE})
        assert refusal.value.code == "conflict"
        with pytest.raises(LedgerError) as denial:
            await ledger.execute("worker:relay", "checklist_done", "elsewhere", first)
        assert denial.value.code == "forbidden"

        done = await ledger.execute("worker:desktop", "checklist_done", "first", first)
        assert done.result == {
            "id": 1,
            **STEPS[0],
            "completion_ref": "fixture evidence",
            "changed": True,
        }
        duplicate = await ledger.execute("worker:desktop", "checklist_done", "first", first)
        assert duplicate.replayed
        assert duplicate.result == done.result
        repeated = await ledger.execute("worker:desktop", "checklist_done", "again", first)
        assert repeated.result == {**done.result, "changed": False}
        assert await archive_ids(ledger) == []
        with pytest.raises(LedgerError, match="Record evidence") as remaining:
            await ledger.execute("orchestrator", "lane_archive", "approved", {"lane": LANE})
        assert "Inspect smoke" not in remaining.value.message

        last = {"lane": LANE, "step": STEPS[1]["step"]}
        result = await ledger.execute("orchestrator", "checklist_done", "last", last)
        assert result.result == {
            "id": 2,
            **STEPS[1],
            "completion_ref": STEPS[1]["ref"],
            "changed": True,
        }
        [proposal] = await archive_ids(ledger)
        await trigger(ledger, "same-proposal", {"propose_archive": {"lane": LANE}})
        assert await runtime(ledger, clock).run_one_action()
        assert await archive_ids(ledger) == [proposal]
        await ledger.execute("orchestrator", "lane_archive", "approved", {"lane": LANE})
        assert await archive_ids(ledger) == []


async def lane_steps(ledger: Ledger) -> list[dict[str, object]]:
    board, *_ = await ledger.snapshot_summary("orchestrator", checklist_lane=LANE)
    [lane] = [lane for lane in board[3] if lane.id == LANE]
    return lane.render()["checklist"]["steps"]


async def test_a_step_closes_by_the_id_the_lane_lists(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS)
        await pull(ledger, 1)
        assert [(step["id"], step["step"]) for step in await lane_steps(ledger)] == [
            (1, "Inspect smoke"),
            (2, "Record evidence"),
        ]
        by_id = {"lane": LANE, "step_id": 2, "ref": "fixture evidence"}
        done = await ledger.execute("worker:desktop", "checklist_done", "by-id", by_id)
        assert done.result == {
            "id": 2,
            **STEPS[1],
            "completion_ref": "fixture evidence",
            "changed": True,
        }
        by_text = {"lane": LANE, "step": "Inspect smoke"}
        text = await ledger.execute("worker:desktop", "checklist_done", "by-text", by_text)
        assert (text.result["id"], text.result["changed"]) == (1, True)
        assert [step["completion_ref"] for step in await lane_steps(ledger)] == [
            "logs/smoke",
            "fixture evidence",
        ]


async def test_a_step_id_survives_new_wording(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS)
        reworded = [{**STEPS[0], "step": "Inspect the smoke run"}, STEPS[1]]
        await ledger.execute(
            "worker:desktop",
            "lane_ready",
            "reworded",
            {"lane": LANE, "pr": 1, "head_sha": SHA, "checklist": reworded},
        )
        await pull(ledger, 1)
        old = {"lane": LANE, "step": "Inspect smoke"}
        with pytest.raises(LedgerError) as miss:
            await ledger.execute("worker:desktop", "checklist_done", "old-text", old)
        assert miss.value.code == "not_found"
        assert miss.value.message == (
            "checklist step 'Inspect smoke' not found; open steps (id: text): "
            "1: 'Inspect the smoke run'; 2: 'Record evidence'"
        )
        done = await ledger.execute(
            "worker:desktop", "checklist_done", "by-id", {"lane": LANE, "step_id": 1}
        )
        assert done.result["step"] == "Inspect the smoke run"
        with pytest.raises(LedgerError, match=r"step id 3 not found; .*2: 'Record evidence'$"):
            await ledger.execute(
                "worker:desktop", "checklist_done", "no-id", {"lane": LANE, "step_id": 3}
            )


@pytest.mark.parametrize(
    ("selector", "message"),
    [
        ({}, "exactly one of step, step_id and follow_up_id"),
        ({"step": "Inspect smoke", "step_id": 1}, "exactly one of step, step_id and follow_up_id"),
        ({"step_id": 0}, "step_id must be a positive integer"),
    ],
)
async def test_a_close_names_one_step(
    tmp_path: Path, selector: dict[str, object], message: str
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, STEPS)
        await pull(ledger, 1)
        with pytest.raises(LedgerError) as refusal:
            await ledger.execute(
                "worker:desktop", "checklist_done", "bad", {"lane": LANE, **selector}
            )
        assert (refusal.value.code, message in refusal.value.message) == ("invalid", True)


async def test_a_step_named_like_an_id_closes_by_its_text(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        steps = [{"step": "2", "owner": "desktop", "ref": "r"}, STEPS[0]]
        await prepare(ledger, steps)
        await pull(ledger, 1)
        done = await ledger.execute(
            "worker:desktop", "checklist_done", "text", {"lane": LANE, "step": "2"}
        )
        assert (done.result["id"], done.result["step"]) == (1, "2")


async def test_empty_ready_proposes_archive_only_when_merged(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await prepare(ledger, [])
        assert await archive_ids(ledger) == []
        await pull(ledger, 1)
        [proposal] = await archive_ids(ledger)
        await pull(ledger, 1)
        assert await archive_ids(ledger) == [proposal]
        await ledger.execute("orchestrator", "lane_archive", "archive-empty", {"lane": LANE})
        assert await archive_ids(ledger) == []
        assert not any(event.kind == CHECKLIST_EMPTY for event in await ledger.events_after(0))


@pytest.mark.parametrize("steps", [[], STEPS])
async def test_actionable_checklist_wakes_the_same_snoozed_proposal(
    tmp_path: Path, steps: list[dict[str, str]]
) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await prepare(ledger, steps)
        await pull(ledger, 2)
        proposal_args = {
            "predicate": {"pr_merged": {"number": 2}},
            "action": {"propose_archive": {"lane": LANE}},
        }
        await ledger.execute("orchestrator", "trigger", "propose-early", proposal_args)
        runner = runtime(ledger, clock)
        assert await runner.run_one_action()
        [item_id] = await archive_ids(ledger)
        original = await ledger.read_open_item("orchestrator", item_id)
        assert original is not None
        assert original.context == {"lane": LANE}
        await ledger.execute("orchestrator", "ack", "not-yet", {"item": item_id})
        assert await archive_ids(ledger) == []

        await pull(ledger, 1)
        for index, row in enumerate(steps):
            await ledger.execute(
                "orchestrator",
                "checklist_done",
                f"step-{index}",
                {"lane": LANE, "step": row["step"]},
            )
        assert await archive_ids(ledger) == [item_id]
        actionable = await ledger.read_open_item("orchestrator", item_id)
        assert actionable is not None
        assert actionable.seq > original.seq
        assert actionable.context == {"lane": LANE, "checklist_version": 1}
        await ledger.execute("orchestrator", "trigger", "propose-late", proposal_args)
        assert await runner.run_one_action()
        assert await ledger.read_open_item("orchestrator", item_id) == actionable


async def test_checklist_empty_fires_once_across_restarts(tmp_path: Path) -> None:
    clock = FixedClock()
    predicate = {"checklist_empty": {"lane": LANE}}
    args = {
        "predicate": predicate,
        "action": {"notify_orchestrator": {"text": "Fixture checklist finished"}},
    }
    first = {"lane": LANE, "step": STEPS[0]["step"]}
    last = {"lane": LANE, "step": STEPS[1]["step"]}
    async with open_ledger(tmp_path, clock) as ledger:
        await prepare(ledger, STEPS)
        await ledger.execute("orchestrator", "trigger", "watch-empty", args)
        [pending] = await ledger.list_triggers("orchestrator", None)
        assert pending["state"] == "open"
        await pull(ledger, 1)
        await ledger.execute("worker:desktop", "checklist_done", "first", first)
        assert await ledger.list_triggers("orchestrator", None) == [pending]

    async with open_ledger(tmp_path, clock) as ledger:
        assert await ledger.list_triggers("orchestrator", None) == [pending]
        await ledger.execute("worker:desktop", "checklist_done", "last", last)
        [fired] = await ledger.list_triggers("orchestrator", None)
        assert (fired["id"], fired["state"]) == (pending["id"], "fired")
        [archive] = await archive_ids(ledger)
        action = await ledger.pending_action()
        assert action is not None
        assert action.key == fired["action_key"]
        [empty] = [event for event in await ledger.events_after(0) if event.kind == CHECKLIST_EMPTY]
        assert empty.fields == {"lane": LANE, "version": 1}
        assert empty.seq < fired["fired_seq"]

    async with open_ledger(tmp_path, clock) as ledger:
        assert await ledger.list_triggers("orchestrator", None) == [fired]
        repeated = await ledger.execute("worker:desktop", "checklist_done", "retry-last", last)
        assert repeated.result["changed"] is False
        assert await archive_ids(ledger) == [archive]
        runner = runtime(ledger, clock)
        assert await runner.run_one_action()
        assert not await runner.run_one_action()
        assert await ledger.list_triggers("orchestrator", None) == [fired]
        events = await ledger.events_after(0)
        assert [event.id for event in events if event.kind == CHECKLIST_EMPTY] == [empty.id]
        assert [event.fields["trigger_id"] for event in events if event.kind == TRIGGER_FIRED] == [
            fired["id"]
        ]
        late = await ledger.execute("orchestrator", "trigger", "already-complete", args)
        triggers = await ledger.list_triggers("orchestrator", None)
        assert next(row for row in triggers if row["id"] == late.result["id"])["state"] == "fired"
        assert [
            event.id for event in await ledger.events_after(0) if event.kind == CHECKLIST_EMPTY
        ] == [empty.id]


async def test_nonfinal_completion_updates_lane_activity_once(tmp_path: Path) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await prepare(ledger, STEPS)
        await pull(ledger, 1)
        await ledger.execute(
            "orchestrator",
            "trigger",
            "idle",
            {
                "predicate": {"lane_idle": {"lane": LANE}},
                "action": {"notify_orchestrator": {"text": "Fixture lane idle"}},
            },
        )
        args = {"lane": LANE, "step": STEPS[0]["step"]}
        clock.advance(14 * 60)
        await ledger.execute("worker:desktop", "checklist_done", "progress", args)
        clock.advance(2 * 60)
        await ledger.append("system", NewEvent("core", "core.tick", "recent-progress"))
        assert (await ledger.list_triggers("orchestrator", None))[0]["state"] == "open"
        clock.advance(14 * 60)
        repeated = await ledger.execute("worker:desktop", "checklist_done", "repeat-step", args)
        assert repeated.result["changed"] is False
        await ledger.append("system", NewEvent("core", "core.tick", "stalled-progress"))
        assert (await ledger.list_triggers("orchestrator", None))[0]["state"] == "fired"
