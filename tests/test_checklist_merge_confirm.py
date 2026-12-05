"""checklist_done right after a merge confirms the merge with a fresh read of GitHub."""

from dataclasses import replace
from typing import Any

import httpx
import pytest

from plotroom.core.events import LedgerError
from plotroom.core.github import PR_MERGED, ObservedPull
from plotroom.core.ledger import CommandResult, Ledger
from test_lane_ready_projection import (
    HELD,
    PUSHED,
    STEPS,
    dropped,
    head_reader,
    kinds,
    lane_row,
    open_pull,
    project,
    pull_json,
    ready,
)
from test_lane_ready_projection import board as board  # the fixture these tests use

MERGED = replace(open_pull(), state="merged", updated_at="2026-11-22T12:00:30Z")


def reading(ledger: Ledger, answer: ObservedPull | None, asked: list[int]) -> None:
    async def read(number: int, _given: str) -> ObservedPull | None:
        asked.append(number)
        return answer

    ledger.read_pull = read


async def armed(ledger: Ledger) -> None:
    """A lane ready at the projected head with a checklist that waits for the merge."""
    await project(ledger, open_pull())
    await ready(ledger, head=HELD, checklist=STEPS)
    assert (await lane_row(ledger))["checklist"]["state"] == "pending"


async def close(ledger: Ledger, request: str = "done", **selector: Any) -> CommandResult:
    args = {"lane": "lane", **(selector or {"step_id": 1})}
    return await ledger.execute("worker:fixture", "checklist_done", request, args)


async def refused(ledger: Ledger) -> str:
    before = await ledger.head_seq()
    with pytest.raises(LedgerError) as raised:
        await close(ledger)
    assert raised.value.code == "conflict"
    assert await ledger.head_seq() == before  # a refusal writes nothing
    return raised.value.message


async def test_a_close_right_after_the_merge_confirms_it_and_closes_the_step(
    board: Ledger,
) -> None:
    await armed(board)
    asked: list[int] = []
    reading(board, MERGED, asked)
    done = await close(board)
    assert done.result == {
        "changed": True,
        "id": 1,
        **STEPS[0],
        "completion_ref": STEPS[0]["ref"],
        "merge": "confirmed_live",
    }
    assert asked == [12]
    checklist = (await lane_row(board))["checklist"]
    assert (checklist["state"], checklist["steps"][0]["completion_ref"]) == (
        "active",
        STEPS[0]["ref"],
    )
    assert (await kinds(board)).count(PR_MERGED) == 1
    seq = await board.head_seq()
    await project(board, MERGED)  # the poll that catches up finds nothing new
    assert await board.head_seq() == seq
    assert (await lane_row(board))["checklist"]["state"] == "active"
    again = await close(board, "again")
    assert again.result["changed"] is False
    assert "merge" not in again.result  # the projection already holds the merge


async def test_a_close_after_the_poll_saw_the_merge_reads_nothing(board: Ledger) -> None:
    await armed(board)
    await project(board, MERGED)
    asked: list[int] = []
    reading(board, MERGED, asked)
    done = await close(board)
    assert done.result["changed"] is True
    assert "merge" not in done.result
    assert asked == []


@pytest.mark.parametrize("state", ["open", "closed"])
async def test_an_unmerged_pr_still_refuses_and_says_so(board: Ledger, state: str) -> None:
    await armed(board)
    reading(board, replace(open_pull(), state=state), [])
    assert await refused(board) == (
        "the lane has no active checklist: its steps open when PR #12 merges, and the projection "
        f"holds it as open as of 2026-11-22T12:00:20Z; GitHub reports PR #12 {state}, not merged"
    )
    assert (await lane_row(board))["checklist"]["state"] == "pending"


async def test_no_answer_from_github_refuses_and_changes_nothing(board: Ledger) -> None:
    await armed(board)
    reading(board, None, [])
    assert (await refused(board)).endswith("; the merge could not be confirmed with GitHub")

    async def failing(_number: int, _given: str) -> ObservedPull | None:
        raise httpx.ConnectError("down")

    board.read_pull = failing
    assert (await refused(board)).endswith("; the merge could not be confirmed with GitHub")
    board.read_pull = None
    assert (await refused(board)).endswith("; the merge could not be confirmed with GitHub")
    assert (await lane_row(board))["checklist"]["state"] == "pending"


async def test_a_merge_at_another_head_is_not_confirmed(board: Ledger) -> None:
    await armed(board)
    reading(board, replace(MERGED, head_sha=PUSHED), [])
    assert (await refused(board)).endswith(
        f"; GitHub reports PR #12 merged with head {PUSHED}, not the checklist's {HELD}"
    )
    assert await dropped(board) == []  # nothing is written; the next poll decides


async def test_a_close_that_would_fail_anyway_is_refused_without_a_read(board: Ledger) -> None:
    await armed(board)
    asked: list[int] = []
    reading(board, MERGED, asked)
    with pytest.raises(LedgerError) as missing:
        await close(board, step_id=9)
    assert missing.value.code == "not_found"
    with pytest.raises(LedgerError) as blank:
        await close(board, step_id=1, ref=" ")
    assert blank.value.code == "invalid"
    assert asked == []


async def test_a_lane_without_a_checklist_is_refused_without_a_read(board: Ledger) -> None:
    await project(board, open_pull())
    await ready(board, head=HELD)
    asked: list[int] = []
    reading(board, MERGED, asked)
    with pytest.raises(LedgerError, match=r"^the lane has no active checklist$"):
        await close(board)
    assert asked == []


async def test_the_daemon_reads_a_merged_pr(board: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    merged = {**pull_json("closed", HELD), "merged_at": "2026-11-22T12:00:30Z"}
    poller = head_reader(board, monkeypatch, httpx.Response(200, json=merged))
    pull = await poller.read_pull(12, HELD)
    assert pull is not None
    assert (pull.state, pull.head_sha) == ("merged", HELD)
    assert await poller.read_open_pull(12, HELD) is None  # the open read still wants open


async def test_a_repeat_read_inside_the_window_says_nothing(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    merged = {**pull_json("closed", HELD), "merged_at": "2026-11-22T12:00:30Z"}
    poller = head_reader(board, monkeypatch, httpx.Response(200, json=merged))
    assert await poller.read_pull(12, HELD) is not None
    assert await poller.read_pull(12, HELD) is None  # throttled: no answer, not "unmerged"
