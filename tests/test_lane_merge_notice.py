"""A lane's worker is told once, by its configured channel, that the lane's PR merged."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import load_config
from plotroom.app.runtime import ProjectRuntime
from plotroom.core.actions import SWITCHBOARD_SEND, Action
from plotroom.core.catalog import build_catalog
from plotroom.core.checklists import ARCHIVE_PROPOSAL
from plotroom.core.events import LedgerError, format_time
from plotroom.core.github import PULL_REQUESTS, ObservedPull, apply_pull_poll
from plotroom.core.item_sweep import sweep_settled_items
from plotroom.core.lane_binding import SessionCheckout
from plotroom.core.lane_merge_notice import LANE_MERGE_UNROUTED
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_OBSERVED
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.merge_notices import LANE_MERGED
from plotroom.core.trigger_actions import DeliveryRoute

REPO = "sample/project"
STAMP = "2026-11-30T10:00:00.000000Z"
MERGE_SHA = "b" * 40
ROUTES = {
    "codex": DeliveryRoute("switchboard", "fixture-peer"),
    "claude": DeliveryRoute("claude", "fixture-session"),
}
WORKERS = frozenset({"codex", "claude", "unrouted"})


@asynccontextmanager
async def open_ledger(directory: Path, clock: FixedClock) -> AsyncGenerator[Ledger]:
    store = SqliteStore("demo", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(
            WORKERS,
            github_repository=REPO,
            delivery_routes=ROUTES,
            shared_workers=frozenset({"codex"}),
        ),
        clock,
        github_repository=REPO,
        drain_enabled=True,
        live_merge_controller=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def start_lanes(ledger: Ledger) -> None:
    for worker in sorted(WORKERS):
        await ledger.execute(
            "orchestrator",
            "lane_start",
            f"start-{worker}",
            {"lane": f"lane-{worker}", "worker": worker, "branch": f"b-{worker}", "work_items": []},
        )


def observed(worker: str, number: int, state: str, sha: str | None = None) -> ObservedPull:
    return ObservedPull(
        number,
        f"b-{worker}",
        "a" * 40,
        REPO,
        state,  # pyright: ignore[reportArgumentType]
        STAMP,
        "",
        False,
        sha,
    )


async def poll(ledger: Ledger, *pulls: ObservedPull) -> None:
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, pulls, STAMP))


async def run_all(ledger: Ledger, clock: FixedClock, sent: list[Action]) -> int:
    async def relay(action: Action) -> None:
        sent.append(action)

    runner = ProjectRuntime(
        ledger,
        clock,
        tick_seconds=60,
        action_attempts=2,
        delivery_routes=ROUTES,
        handlers={SWITCHBOARD_SEND: relay},
    )
    count = 0
    while await runner.run_one_action():
        count += 1
    return count


async def unrouted_items(ledger: Ledger) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind == LANE_MERGE_UNROUTED]


async def test_each_worker_gets_one_message_and_a_restart_adds_none(tmp_path: Path) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        await poll(ledger, *(observed(w, n, "open") for n, w in enumerate(sorted(WORKERS), 1)))
        await poll(
            ledger,
            *(observed(w, n, "merged", MERGE_SHA) for n, w in enumerate(sorted(WORKERS), 1)),
        )
        events = [e for e in await ledger.events_after(0, limit=250) if e.kind == MERGE_OBSERVED]
        assert len(events) == 3
        assert await run_all(ledger, clock, sent) == 2  # codex and claude; unrouted has none

        [message] = [action.payload for action in sent]
        assert message["to"] == "fixture-peer"
        assert message["body"] == f"Pull request #2 of lane lane-codex merged as {MERGE_SHA}."
        lease = (await ledger.execute("drain", "outbox_lease", "lease-1", {})).result["lease"]
        assert lease["session_id"] == "fixture-session"
        assert lease["text"] == f"Pull request #1 of lane lane-claude merged as {MERGE_SHA}."

        [item] = await unrouted_items(ledger)
        assert item.role == "orchestrator"
        assert (item.context["lane"], item.context["worker"]) == ("lane-unrouted", "unrouted")
        assert item.context["merge_sha"] == MERGE_SHA

    async with open_ledger(tmp_path, clock) as ledger:
        later: list[Action] = []
        await poll(ledger, observed("codex", 2, "merged", MERGE_SHA))
        await poll(ledger, observed("claude", 1, "merged", MERGE_SHA))
        assert await run_all(ledger, clock, later) == 0
        assert later == []
        assert len(await unrouted_items(ledger)) == 1
        again = (await ledger.execute("drain", "outbox_lease", "lease-2", {})).result["lease"]
        assert again is None or again["action_key"] == lease["action_key"]


async def test_a_merge_commit_that_arrives_late_is_told_once_when_it_arrives(
    tmp_path: Path,
) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"))
        await poll(ledger, observed("codex", 1, "merged"))
        assert await run_all(ledger, clock, sent) == 0  # no merge commit yet: nothing to tell
        pull = await ledger.pull_request(REPO, 1)
        assert pull is not None
        await ledger.run(
            "system",
            lambda uow: uow.save_pull_request(
                replace(pull, merge_commit_sha=MERGE_SHA), merge_sha_only=True
            ),
        )
        assert await run_all(ledger, clock, sent) == 1
        assert MERGE_SHA in sent[0].payload["body"]


async def test_a_pull_request_outside_any_lane_tells_no_one(tmp_path: Path) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await poll(ledger, observed("loose", 5, "open"))
        await poll(ledger, observed("loose", 5, "merged", MERGE_SHA))
        assert await run_all(ledger, clock, []) == 0
        assert await unrouted_items(ledger) == []


def test_the_documented_configuration_loads_with_both_routes(tmp_path: Path) -> None:
    text = (Path(__file__).parent.parent / "docs" / "lane-merge-notices.md").read_text()
    block = text.split("```toml\n", 1)[1].split("```", 1)[0]
    (tmp_path / "plotroom.toml").write_text(f'data_dir = "data"\n\n{block}')
    config = load_config(tmp_path / "plotroom.toml", {})
    assert config.delivery_routes["example"] == {
        "codex-worker": DeliveryRoute("switchboard", "codex-worker"),
        "claude-worker": DeliveryRoute("claude", "22222222-2222-4222-8222-222222222222"),
    }


async def test_a_pattern_lane_is_told_when_a_pr_on_its_pattern_merges(
    tmp_path: Path,
) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "pattern",
            {
                "lane": "lane-pattern",
                "worker": "codex",
                "branch": "feature/base",
                "branch_pattern": "feature/*",
                "work_items": [],
            },
        )
        pull = ObservedPull(9, "feature/other", "a" * 40, REPO, "open", STAMP, "")
        await poll(ledger, pull)
        await poll(ledger, replace(pull, state="merged", merge_commit_sha=MERGE_SHA))
        assert await run_all(ledger, clock, sent) == 1
        assert sent[0].payload["body"].startswith("Pull request #9 of lane lane-pattern merged")


CHECKLIST = [{"step": "Verify", "owner": "codex", "ref": "fixture:verify"}]


async def items_of(ledger: Ledger, *kinds: str) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind in kinds]


async def test_a_merged_lane_with_an_open_checklist_names_the_merge(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"))
        ready = {"lane": "lane-codex", "pr": 1, "head_sha": "a" * 40, "checklist": CHECKLIST}
        await ledger.execute("orchestrator", "lane_ready", "ready", ready)
        await poll(ledger, observed("codex", 1, "merged", MERGE_SHA))
        summary, _ = await ledger.snapshot_board("orchestrator")
        lanes = summary[3]
        [lane] = [lane for lane in lanes if lane.id == "lane-codex"]
        assert lane.render()["merged_pr"] == 1
        assert [lane.id for lane in lanes if "merged_pr" in lane.render()] == ["lane-codex"]
        # The open checklist proposes the archive when it empties, not the merge.
        assert await items_of(ledger, ARCHIVE_PROPOSAL) == []


async def test_a_merge_with_no_checklist_proposes_the_archive_until_new_work(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"))
        await poll(ledger, observed("codex", 1, "merged", MERGE_SHA))
        [proposal] = await items_of(ledger, ARCHIVE_PROPOSAL)
        assert proposal.context == {"lane": "lane-codex"}
        await poll(ledger, observed("codex", 2, "open"))
        ready = {"lane": "lane-codex", "pr": 2, "head_sha": "a" * 40}
        await ledger.execute("orchestrator", "lane_ready", "again", ready)
        assert await items_of(ledger, ARCHIVE_PROPOSAL) == []


async def test_a_merge_beside_another_open_pr_of_the_lane_proposes_nothing(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"), observed("codex", 2, "open"))
        await poll(ledger, observed("codex", 1, "merged", MERGE_SHA))
        assert await items_of(ledger, ARCHIVE_PROPOSAL) == []


async def test_archiving_a_lane_closes_its_merge_notice(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("unrouted", 3, "open"))
        await poll(ledger, observed("unrouted", 3, "merged", MERGE_SHA))
        assert len(await unrouted_items(ledger)) == 1
        await ledger.execute("orchestrator", "lane_archive", "end", {"lane": "lane-unrouted"})
        assert await unrouted_items(ledger) == []


async def test_the_tick_closes_a_notice_left_for_an_archived_lane(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await ledger.execute("orchestrator", "lane_archive", "end", {"lane": "lane-unrouted"})
        for subject, lane in (("gone", "lane-unrouted"), ("held", "lane-codex")):
            await ledger.run(
                "system",
                lambda uow, subject=subject, lane=lane: uow.raise_item(
                    LANE_MERGE_UNROUTED, subject, "orchestrator", {"lane": lane}
                ),
            )
        await ledger.run(
            "system", lambda uow: sweep_settled_items(uow, repository=REPO, policy=GatePolicy())
        )
        assert [item.subject_ref for item in await unrouted_items(ledger)] == ["held"]


async def test_a_shared_workers_lane_is_told_through_an_item_naming_it(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        for name in ("one", "two"):
            lane: dict[str, Any] = {
                "lane": name,
                "worker": "unrouted",
                "branch": f"b-{name}",
                "work_items": [],
            }
            await ledger.execute("orchestrator", "lane_start", name, lane)
        await poll(ledger, observed("one", 1, "open"))
        await poll(ledger, observed("one", 1, "merged", MERGE_SHA))
        assert await unrouted_items(ledger) == []
        _, rows = await ledger.read_next("worker:unrouted", 0, 50)
        [item] = [row for row in rows if row.kind == LANE_MERGED]
        assert (item.role, item.context["lane"]) == ("worker:unrouted", "one")
        assert MERGE_SHA in item.context["text"]
        await ledger.execute("orchestrator", "lane_archive", "end", {"lane": "one"})
        assert await items_of(ledger, LANE_MERGED) == []


async def test_an_imported_checklist_withdraws_the_proposal_of_the_work_before(
    tmp_path: Path,
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"))
        await poll(ledger, observed("codex", 1, "merged", MERGE_SHA))
        assert len(await items_of(ledger, ARCHIVE_PROPOSAL)) == 1
        await poll(ledger, observed("codex", 2, "open"))
        rows = {"lane": "lane-codex", "rows": CHECKLIST}
        await ledger.execute("orchestrator", "checklist_import", "import", rows)
        assert await items_of(ledger, ARCHIVE_PROPOSAL) == []


def reminder_runtime(ledger: Ledger, clock: FixedClock) -> ProjectRuntime:
    return ProjectRuntime(ledger, clock, tick_seconds=1, action_attempts=2, workers=WORKERS)


@pytest.mark.parametrize("bulk", [False, True])
async def test_acknowledged_merge_notices_remind_each_owner_on_the_fixed_interval(
    tmp_path: Path, bulk: bool
) -> None:
    clock = FixedClock()
    actual_merge = format_time(clock.now())
    clock.advance(3600)
    lane = "lane-unrouted"
    owned = [*CHECKLIST, {"step": "Record", "owner": "codex", "ref": "fixture:record"}]
    unmapped = [
        {"step": "Report", "owner": "unmapped", "ref": "fixture:report"},
        {"step": "Log", "owner": "unmapped", "ref": "fixture:log"},
    ]
    steps = owned + unmapped
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        runner = reminder_runtime(ledger, clock)
        await poll(ledger, observed("unrouted", 1, "open"))
        ready = {"lane": lane, "pr": 1, "head_sha": "a" * 40, "checklist": steps}
        await ledger.execute("orchestrator", "lane_ready", "ready", ready)
        await poll(
            ledger, replace(observed("unrouted", 1, "merged", MERGE_SHA), merged_at=actual_merge)
        )
        [notice] = await unrouted_items(ledger)
        if bulk:
            await ledger.execute("orchestrator", "ack_kind", "merge", {"kind": notice.kind})
        else:
            await ledger.execute("orchestrator", "ack", "merge", {"item": notice.id})
        assert await unrouted_items(ledger) == []

        clock.advance(23 * 3600 - 1)
        assert await runner.tick_if_due()
        assert await items_of(ledger, "checklist_reminder") == []
        clock.advance(1)
        assert await runner.tick_if_due()
        by_owner = {
            item.context["owner"]: item for item in await items_of(ledger, "checklist_reminder")
        }
        assert set(by_owner) == {"codex", "unmapped"}
        unmapped_reminder = by_owner["unmapped"]
        assert unmapped_reminder.role == "orchestrator"
        assert [step["step"] for step in unmapped_reminder.context["steps"]] == ["Report", "Log"]
        _, worker_items = await ledger.read_next("worker:codex", 0, 50)
        [worker_reminder] = [item for item in worker_items if item.kind == "checklist_reminder"]
        assert worker_reminder.id == by_owner["codex"].id
        assert worker_reminder.context["lane"] == lane
        assert [step["step"] for step in worker_reminder.context["steps"]] == ["Verify", "Record"]

        checkout = SessionCheckout("worktree", branch="b-codex")
        with pytest.raises(LedgerError) as denied:
            await ledger.execute(
                "worker:codex",
                "checklist_done",
                "other-lane",
                {"lane": lane, "step_id": 1},
                checkout=checkout,
            )
        assert denied.value.code == "forbidden"
        snooze = await ledger.execute(
            "worker:codex", "ack", "reminder", {"item": worker_reminder.id}, checkout=checkout
        )
        assert snooze.result["state"] == "snoozed"
        await ledger.execute(
            "orchestrator", "checklist_done", "one-step", {"lane": lane, "step_id": 1}
        )
        await ledger.execute(
            "orchestrator", "checklist_done", "report", {"lane": lane, "step_id": 3}
        )

    async with open_ledger(tmp_path, clock) as ledger:
        runner = reminder_runtime(ledger, clock)
        before_tick = await ledger.head_seq()
        clock.advance(24 * 3600 - 1)
        assert await runner.tick_if_due()
        assert await ledger.read_open_item("worker:codex", worker_reminder.id) is None
        updated = await ledger.read_open_item("orchestrator", unmapped_reminder.id)
        assert updated is not None
        assert updated.seq == unmapped_reminder.seq
        assert updated.context["published_at"] == unmapped_reminder.context["published_at"]
        assert [step["step"] for step in updated.context["steps"]] == ["Log"]

        async def unexpected_progress(_elapsed: float, _cap: float) -> None:
            pytest.fail("a zero-time wait should not report progress")

        _, change = await ledger.wait_for_item("orchestrator", before_tick, 0, unexpected_progress)
        assert change is None
        clock.advance(1)
        assert await runner.tick_if_due()
        reopened = await ledger.read_open_item("worker:codex", worker_reminder.id)
        assert reopened is not None
        assert [step["step"] for step in reopened.context["steps"]] == ["Record"]
        refreshed = await ledger.read_open_item("orchestrator", unmapped_reminder.id)
        assert refreshed is not None
        assert refreshed.context["published_at"] == format_time(clock.now())
        assert [step["step"] for step in refreshed.context["steps"]] == ["Log"]
        for step_id in (2, 4):
            await ledger.execute(
                "orchestrator",
                "checklist_done",
                f"done-{step_id}",
                {"lane": lane, "step_id": step_id},
            )
        for delay in (1, 3 * 24 * 3600):
            clock.advance(delay)
            assert await runner.tick_if_due()
            assert await items_of(ledger, "checklist_reminder") == []


async def test_recorded_activation_time_survives_late_merge_enrichment(tmp_path: Path) -> None:
    clock = FixedClock()
    actual_merge = format_time(clock.now())
    clock.advance(3600)
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        runner = reminder_runtime(ledger, clock)
        await poll(ledger, observed("codex", 1, "open"))
        await ledger.execute(
            "orchestrator",
            "lane_ready",
            "ready",
            {"lane": "lane-codex", "pr": 1, "head_sha": "a" * 40, "checklist": CHECKLIST},
        )
        merged = observed("codex", 1, "merged", MERGE_SHA)
        await poll(ledger, merged)
        clock.advance(23 * 3600)
        await poll(ledger, replace(merged, merged_at=actual_merge))
        pull = await ledger.pull_request(REPO, 1)
        assert pull is not None
        assert pull.merged_at == actual_merge
        assert await runner.tick_if_due()
        assert await items_of(ledger, "checklist_reminder") == []
        clock.advance(3600)
        assert await runner.tick_if_due()
        [item] = await items_of(ledger, "checklist_reminder")
        assert item.context["lane"] == "lane-codex"


async def test_a_shared_worker_cannot_ack_its_sibling_lanes_reminder(tmp_path: Path) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "sibling",
            {"lane": "sibling", "worker": "codex", "branch": "b-sibling", "work_items": []},
        )
        await poll(ledger, observed("sibling", 1, "open"))
        await ledger.execute(
            "orchestrator",
            "lane_ready",
            "ready",
            {
                "lane": "sibling",
                "pr": 1,
                "head_sha": "a" * 40,
                "checklist": CHECKLIST,
            },
        )
        await poll(ledger, observed("sibling", 1, "merged", MERGE_SHA))
        runner = reminder_runtime(ledger, clock)
        clock.advance(24 * 3600)
        assert await runner.tick_if_due()
        [item] = await items_of(ledger, "checklist_reminder")
        with pytest.raises(LedgerError) as denied:
            await ledger.execute(
                "worker:codex",
                "ack",
                "sibling",
                {"item": item.id},
                checkout=SessionCheckout("worktree", branch="b-codex"),
            )
        assert denied.value.code == "forbidden"
        result = await ledger.execute(
            "worker:codex",
            "ack",
            "sibling",
            {"item": item.id},
            checkout=SessionCheckout("worktree", branch="b-sibling"),
        )
        assert result.result["state"] == "snoozed"
