"""A lane with a branch pattern takes a PR on any branch the pattern matches, and binds to it."""

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError
from plotroom.core.lanes import LANE_BRANCH_CHANGED
from plotroom.core.ledger import Ledger
from test_lane_ready_projection import HELD, PUSHED, REPO, STEPS, open_pull, project

FIRST = "fixture/one"
SECOND = "fixture/two"
PATTERN = "fixture/*"


@pytest.fixture
async def board(tmp_path: Path) -> AsyncIterator[Ledger]:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"fixture", "other"}), github_repository=REPO),
        FixedClock(),
        github_repository=REPO,
    )
    ledger.start()
    try:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "start",
            {
                "lane": "lane",
                "worker": "fixture",
                "branch": FIRST,
                "branch_pattern": PATTERN,
                "work_items": [],
            },
        )
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def ready(ledger: Ledger, request: str = "ready", **extra: Any) -> dict[str, Any]:
    args = {"lane": "lane", "pr": 12, "head_sha": HELD, **extra}
    return (await ledger.execute("worker:fixture", "lane_ready", request, args)).result


async def lane_row(ledger: Ledger) -> dict[str, Any]:
    summary, *_ = await ledger.snapshot_summary("orchestrator", checklist_lane="lane")
    [lane] = [lane for lane in summary[3] if lane.id == "lane"]
    return lane.render()


async def branch_changes(ledger: Ledger) -> list[dict[str, Any]]:
    return [
        dict(event.fields)
        for event in await ledger.events_after(0)
        if event.kind == LANE_BRANCH_CHANGED
    ]


async def set_branch(ledger: Ledger, branch: str, role: str = "orchestrator") -> dict[str, Any]:
    args = {"lane": "lane", "branch": branch}
    return (await ledger.execute(role, "lane_branch", f"to-{branch}", args)).result


async def test_a_pr_on_a_matching_branch_is_accepted_and_binds_the_lane(board: Ledger) -> None:
    await project(board, open_pull(branch=SECOND))
    result = await ready(board, checklist=STEPS)
    assert (result["state"], result["branch"], result["pr"]) == ("ready", SECOND, 12)
    assert result["branch_pattern"] is None
    assert await branch_changes(board) == [{"lane": "lane", "from": FIRST, "to": SECOND}]
    # Bound from now on: the poll that sees the merge activates the checklist.
    merged = replace(open_pull(branch=SECOND), state="merged", updated_at="2026-11-22T12:00:30Z")
    await project(board, merged)
    lane = await lane_row(board)
    assert (lane["branch"], lane["checklist"]["state"]) == (SECOND, "active")


async def test_a_matching_pr_the_projection_has_not_seen_is_confirmed_and_bound(
    board: Ledger,
) -> None:
    await project(board)  # a first poll with no PR

    async def read(number: int, _given: str) -> Any:
        return replace(open_pull(number, PUSHED, SECOND), updated_at="2026-11-22T12:00:09Z")

    board.read_open_pull = read
    result = await ready(board, head_sha=PUSHED)
    assert (result["state"], result["branch"], result["head_sha"]) == ("ready", SECOND, PUSHED)


async def test_a_branch_outside_the_pattern_is_refused_and_names_both(board: Ledger) -> None:
    await project(board, open_pull(branch="elsewhere"))
    with pytest.raises(LedgerError) as refused:
        await ready(board)
    assert refused.value.code == "conflict"
    assert refused.value.message.endswith(
        f"the projection holds PR #12 on branch elsewhere as of 2026-11-22T12:00:20Z, which is "
        f"not the lane's branch {FIRST} or its pattern {PATTERN}"
    )
    assert (await lane_row(board))["branch"] == FIRST


async def test_an_unseen_pr_outside_the_pattern_is_refused(board: Ledger) -> None:
    await project(board)

    async def read(number: int, _given: str) -> Any:
        return open_pull(number, HELD, "elsewhere")

    board.read_open_pull = read
    with pytest.raises(LedgerError) as refused:
        await ready(board)
    assert refused.value.message.endswith(
        f"the projection has no PR #12 as of 2026-11-22T12:00:20Z; GitHub has PR #12 on branch "
        f"elsewhere, which is not the lane's branch {FIRST} or its pattern {PATTERN}"
    )
    assert await branch_changes(board) == []


async def test_the_orchestrator_sets_a_matching_branch(board: Ledger) -> None:
    changed = await set_branch(board, SECOND)
    assert (changed["branch"], changed["state"], changed["pr"]) == (SECOND, "active", None)
    assert await branch_changes(board) == [{"lane": "lane", "from": FIRST, "to": SECOND}]
    assert (await set_branch(board, SECOND))["branch"] == SECOND  # no change, no event
    assert len(await branch_changes(board)) == 1


@pytest.mark.parametrize("pr_branch", [FIRST, SECOND])
@pytest.mark.parametrize("merge", [False, True])
async def test_only_an_unbound_pattern_blocks_a_sibling_lane(
    board: Ledger, pr_branch: str, merge: bool
) -> None:
    args: dict[str, Any] = {
        "lane": "sibling",
        "worker": "fixture",
        "branch": "fixture/sibling",
        "work_items": [],
    }
    with pytest.raises(LedgerError, match="can match the same branch"):
        await board.execute("orchestrator", "lane_start", "before-ready", args)

    pull = open_pull(branch=pr_branch)
    await project(board, pull)
    await ready(board, checklist=STEPS)
    if merge:
        await project(board, replace(pull, state="merged", updated_at="2026-11-22T12:00:30Z"))
    lane = await lane_row(board)
    assert (lane["branch"], lane["branch_pattern"]) == (pr_branch, None)
    assert (await board.execute("orchestrator", "lane_start", "after-ready", args)).result[
        "id"
    ] == ("sibling")
    with pytest.raises(LedgerError, match="can match the same branch"):
        await board.execute(
            "orchestrator",
            "lane_start",
            "exact-branch",
            {**args, "lane": "exact", "branch": pr_branch},
        )


async def test_a_merge_with_a_unique_pattern_owner_binds_the_lane_without_ready(
    board: Ledger,
) -> None:
    pull = open_pull(branch=SECOND)
    await project(board, pull)
    await project(board, replace(pull, state="merged", updated_at="2026-11-22T12:00:30Z"))
    lane = await lane_row(board)
    assert (lane["branch"], lane["branch_pattern"]) == (SECOND, None)
    args: dict[str, Any] = {
        "lane": "sibling",
        "worker": "fixture",
        "branch": FIRST,
        "work_items": [],
    }
    result = await board.execute("orchestrator", "lane_start", "after-unreported-merge", args)
    assert result.result["id"] == "sibling"


async def test_initial_merge_history_keeps_an_unbound_pattern(board: Ledger) -> None:
    historical = replace(open_pull(branch=SECOND), state="merged")
    await project(board, historical)
    lane = await lane_row(board)
    assert (lane["branch"], lane["branch_pattern"]) == (FIRST, PATTERN)


@pytest.mark.parametrize(
    ("branch", "role", "code", "message"),
    [
        ("other/x", "orchestrator", "conflict", "does not match the lane's pattern 'fixture/*'"),
        (SECOND, "worker:fixture", "forbidden", "may not execute lane_branch"),
        (" ", "orchestrator", "invalid", "branch must be non-empty"),
    ],
)
async def test_a_branch_change_is_refused(
    board: Ledger, branch: str, role: str, code: str, message: str
) -> None:
    with pytest.raises(LedgerError) as refused:
        await set_branch(board, branch, role)
    assert (refused.value.code, message in refused.value.message) == (code, True)
    assert (await lane_row(board))["branch"] == FIRST


async def test_two_lanes_cannot_bind_one_branch(board: Ledger) -> None:
    await board.execute(
        "orchestrator",
        "lane_start",
        "other",
        {"lane": "taken", "worker": "other", "branch": SECOND, "work_items": []},
    )
    with pytest.raises(LedgerError, match="lane 'taken' is already bound to branch 'fixture/two'"):
        await set_branch(board, SECOND)
    await project(board, open_pull(branch=SECOND))
    with pytest.raises(LedgerError, match="already bound"):
        await ready(board)


async def test_a_lane_without_a_pattern_keeps_its_branch(tmp_path: Path) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(frozenset({"fixture"})), FixedClock())
    ledger.start()
    try:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "start",
            {"lane": "lane", "worker": "fixture", "branch": FIRST, "work_items": []},
        )
        with pytest.raises(LedgerError, match="no branch_pattern"):
            await set_branch(ledger, SECOND)
    finally:
        await ledger.stop()
        await store.close()
