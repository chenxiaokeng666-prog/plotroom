"""lane_ready accepts a head a fresh read confirms, and a refusal says what the projection holds."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import details as github_details
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError
from plotroom.core.github import (
    PR_HEAD_CHANGED,
    PR_OPENED,
    PULL_REQUESTS,
    ObservedPull,
    apply_pull_poll,
)
from plotroom.core.ledger import CommandResult, Ledger

REPO = "fixture/repo"
BRANCH = "fixture-branch"
HELD = "a" * 40
PUSHED = "b" * 40
AS_OF = "2026-11-22T12:00:20Z"
STEPS = [{"step": "Verify merge", "owner": "fixture", "ref": "git://merge"}]


@pytest.fixture
async def board(tmp_path: Path) -> AsyncIterator[Ledger]:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"fixture"}), github_repository=REPO),
        FixedClock(),
        github_repository=REPO,
    )
    ledger.start()
    try:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "start",
            {"lane": "lane", "worker": "fixture", "branch": BRANCH, "work_items": []},
        )
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def project(ledger: Ledger, *pulls: ObservedPull) -> None:
    baseline = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.run(
        "system", lambda uow: apply_pull_poll(uow, REPO, baseline, pulls, AS_OF)
    )


def open_pull(number: int = 12, head: str = HELD, branch: str = BRANCH) -> ObservedPull:
    return ObservedPull(number, branch, head, REPO, "open", "2026-11-22T12:00:01Z", "Fixture")


def pushed(number: int = 12, head: str = PUSHED) -> ObservedPull:
    """The pull as a read on demand finds it after a push the list poll has not seen."""
    return replace(open_pull(number, head), updated_at="2026-11-22T12:00:09Z")


def answering(ledger: Ledger, answer: ObservedPull | None, asked: list[int] | None = None) -> None:
    async def read(number: int, _given: str) -> ObservedPull | None:
        if asked is not None:
            asked.append(number)
        return answer

    ledger.read_open_pull = read


async def ready(
    ledger: Ledger, request: str = "ready", *, pr: int = 12, head: str = PUSHED, **extra: Any
) -> CommandResult:
    args = {"lane": "lane", "pr": pr, "head_sha": head, **extra}
    return await ledger.execute("worker:fixture", "lane_ready", request, args)


async def lane_row(ledger: Ledger) -> dict[str, Any]:
    summary, *_ = await ledger.snapshot_summary("orchestrator", checklist_lane="lane")
    return summary[3][0].render()


async def dropped(ledger: Ledger) -> list[str]:
    _, items = await ledger.read_next("orchestrator", 0, 100)
    return [item.subject_ref for item in items if item.kind == "checklist_dropped"]


async def kinds(ledger: Ledger) -> list[str]:
    return [event.kind for event in await ledger.events_after(0)]


async def refusal(ledger: Ledger, *, pr: int = 12, head: str = PUSHED) -> str:
    before = await ledger.head_seq()
    with pytest.raises(LedgerError) as raised:
        await ready(ledger, pr=pr, head=head)
    assert raised.value.code == "conflict"
    assert await ledger.head_seq() == before  # a refusal writes nothing
    return raised.value.message


async def test_a_head_the_projection_has_not_polled_names_the_held_head_and_the_time(
    board: Ledger,
) -> None:
    await project(board, open_pull())
    message = await refusal(board)
    assert message == (
        "the PR and head must match the open GitHub projection: the projection holds head "
        f"{HELD} for PR #12 as of {AS_OF}, not the given {PUSHED}"
    )
    assert "behind" not in message  # no read confirmed it


@pytest.mark.parametrize("checklist", [False, True])
async def test_a_merge_clears_waiting_but_an_open_poll_preserves_it(
    board: Ledger, checklist: bool
) -> None:
    pull = open_pull()
    await project(board, pull)
    extra: dict[str, Any] = {"checklist": STEPS} if checklist else {}
    await ready(board, head=HELD, **extra)
    await board.execute(
        "orchestrator", "lane_update", "waiting", {"lane": "lane", "waiting_on": "orchestrator"}
    )
    other = replace(pull, number=13, state="closed", updated_at="2026-11-22T12:00:25Z")
    await project(board, pull, other)
    assert (await lane_row(board))["waiting_on"] == "orchestrator"
    assert "core.lane_waiting_cleared" not in await kinds(board)
    assert len((await board.read_next("orchestrator", 0, 10, "lane_waiting"))[1]) == 1

    merged = replace(pull, state="merged", updated_at="2026-11-22T12:00:30Z")
    await project(board, merged)
    await project(board, merged)
    assert (await lane_row(board))["waiting_on"] is None
    assert (await board.read_next("orchestrator", 0, 10, "lane_waiting"))[1] == []
    [event] = [
        event for event in await board.events_after(0) if event.kind == "core.lane_waiting_cleared"
    ]
    assert event.lane_id == "lane"
    assert event.fields == {"lane": "lane", "pr": 12, "waiting_on": "orchestrator"}


async def test_a_merge_clears_waiting_after_the_pr_head_moved(board: Ledger) -> None:
    await project(board, open_pull())
    await ready(board, head=HELD, checklist=STEPS)
    await board.execute(
        "orchestrator", "lane_update", "waiting", {"lane": "lane", "waiting_on": "orchestrator"}
    )
    latest = pushed()
    await project(board, latest)
    lane = await lane_row(board)
    assert (lane["state"], lane["waiting_on"]) == ("active", "orchestrator")
    await project(board, replace(latest, state="merged", updated_at="2026-11-22T12:00:30Z"))
    assert (await lane_row(board))["waiting_on"] is None
    assert (await kinds(board)).count("core.lane_waiting_cleared") == 1


@pytest.mark.parametrize("prior_ready", [False, True])
async def test_a_merge_keeps_a_waiting_note_set_while_the_lane_was_active(
    board: Ledger, prior_ready: bool
) -> None:
    pull = open_pull()
    await project(board, pull)
    if prior_ready:
        await ready(board, head=HELD, checklist=STEPS)
        await board.execute(
            "orchestrator",
            "lane_update",
            "waiting-before-push",
            {"lane": "lane", "waiting_on": "orchestrator"},
        )
        pull = pushed()
        await project(board, pull)
    await board.execute(
        "orchestrator", "lane_update", "waiting", {"lane": "lane", "waiting_on": "orchestrator"}
    )
    assert (await lane_row(board))["state"] == "active"
    await project(board, replace(pull, state="merged", updated_at="2026-11-22T12:00:30Z"))
    assert (await lane_row(board))["waiting_on"] == "orchestrator"
    assert "core.lane_waiting_cleared" not in await kinds(board)


async def test_a_fresh_read_with_the_given_head_accepts_it_in_the_same_call(
    board: Ledger,
) -> None:
    await project(board, open_pull())
    cursor = await board.fetch_cursor(REPO, PULL_REQUESTS)
    asked: list[int] = []
    answering(board, pushed(), asked)
    result = await ready(board)
    assert (result.result["state"], result.result["head_sha"]) == ("ready", PUSHED)
    assert asked == [12]
    row = await board.pull_request(REPO, 12)
    assert row is not None
    assert row.head_sha == PUSHED
    assert (await lane_row(board))["head_sha"] == PUSHED
    assert PR_HEAD_CHANGED in await kinds(board)
    assert await board.fetch_cursor(REPO, PULL_REQUESTS) == cursor  # the list walk is unmoved
    seq = await board.head_seq()
    await project(board, pushed())  # the poll that catches up finds nothing new
    assert await board.head_seq() == seq
    assert (await lane_row(board))["state"] == "ready"


async def test_a_new_pr_the_projection_has_no_row_for_is_added_and_accepted(
    board: Ledger,
) -> None:
    await project(board)
    answering(board, pushed())
    result = await ready(board, checklist=STEPS)
    assert result.result["state"] == "ready"
    row = await board.pull_request(REPO, 12)
    assert row is not None
    assert (row.head_sha, row.state) == (PUSHED, "open")
    assert PR_OPENED in await kinds(board)
    assert (await lane_row(board))["checklist"]["head_sha"] == PUSHED


async def test_a_missing_row_before_the_first_list_poll_is_refused_without_a_read(
    board: Ledger,
) -> None:
    asked: list[int] = []
    answering(board, pushed(), asked)
    assert (await refusal(board)).endswith("the projection has no PR #12")
    assert asked == []


async def test_a_retry_of_an_accepted_call_returns_the_recorded_result_without_a_read(
    board: Ledger,
) -> None:
    await project(board, open_pull())
    asked: list[int] = []
    answering(board, pushed(), asked)
    first = await ready(board)
    again = await ready(board)
    assert again.replayed
    assert again.result == first.result
    assert asked == [12]


async def test_concurrent_calls_with_one_request_id_record_one_result(board: Ledger) -> None:
    await project(board, open_pull())
    answering(board, pushed())
    results = await asyncio.gather(ready(board), ready(board))
    assert sorted(result.replayed for result in results) == [False, True]
    assert (await kinds(board)).count("core.lane_ready") == 1


def item_changes(directory: Path) -> int:
    with sqlite3.connect(SqliteStore("demo", directory).path) as read:
        return read.execute("SELECT count(*) FROM item_changes").fetchone()[0]


async def test_a_new_checklist_on_an_unpolled_push_replaces_the_old_one_silently(
    board: Ledger, tmp_path: Path
) -> None:
    await project(board, open_pull())
    await ready(board, "first", head=HELD, checklist=STEPS)

    asked: list[str] = []

    async def merges(before: str, _after: str) -> bool:
        asked.append(before)
        return False

    board.read_head_merge = merges
    answering(board, pushed())
    changes = item_changes(tmp_path)
    await ready(board, "second", checklist=STEPS)
    checklist = (await lane_row(board))["checklist"]
    assert (checklist["state"], checklist["head_sha"]) == ("pending", PUSHED)
    assert await dropped(board) == []
    assert item_changes(tmp_path) == changes
    assert asked == []


@pytest.mark.parametrize("merge_only", [True, False])
async def test_a_bare_ready_follows_the_same_head_move_rules_as_a_poll(
    board: Ledger, merge_only: bool
) -> None:
    await project(board, open_pull())
    await ready(board, "first", head=HELD, checklist=STEPS)
    asked: list[tuple[str, str]] = []

    async def merges(before: str, after: str) -> bool:
        asked.append((before, after))
        return merge_only

    board.read_head_merge = merges
    answering(board, pushed())
    await ready(board, "second")
    row = await lane_row(board)
    assert asked == [(HELD, PUSHED)]
    assert (row["state"], row["head_sha"]) == ("ready", PUSHED)
    if merge_only:
        assert (row["checklist"]["state"], row["checklist"]["head_sha"]) == ("pending", PUSHED)
        assert await dropped(board) == []
    else:
        assert "checklist" not in row
        assert await dropped(board) == ["lane"]


@pytest.mark.parametrize(
    "answer",
    [
        replace(pushed(), branch="another-branch"),
        replace(pushed(), head_repository="someone/fork"),
        replace(pushed(), head_repository=None),
        replace(pushed(), number=13),
        replace(pushed(), state="closed"),
        replace(pushed(), state="merged"),
    ],
)
@pytest.mark.parametrize("held", [True, False])
async def test_a_read_that_is_not_the_lanes_open_pr_is_refused(
    board: Ledger, answer: ObservedPull, held: bool
) -> None:
    await project(board, *([open_pull()] if held else []))
    asked: list[int] = []
    answering(board, answer, asked)
    message = await refusal(board)
    assert asked == [12]
    seen = f"not the given {PUSHED}" if held else f"no PR #12 as of {AS_OF}"
    if answer.branch == "another-branch":  # the read showed the branch, so the refusal names it
        seen += "; GitHub has PR #12 on branch another-branch, which is not the lane's branch "
        seen += "fixture-branch"
    assert message.endswith(seen)
    row = await board.pull_request(REPO, 12)
    assert (row.head_sha if row is not None else None) == (HELD if held else None)


@pytest.mark.parametrize("answer", [None, pushed(head="c" * 40)])
async def test_the_no_row_refusal_is_unchanged_without_a_confirming_read(
    board: Ledger, answer: ObservedPull | None
) -> None:
    await project(board)
    answering(board, answer)
    message = await refusal(board)
    assert message == (
        f"the PR and head must match the open GitHub projection: the projection has no PR #12 "
        f"as of {AS_OF}"
    )
    assert await board.pull_request(REPO, 12) is None


async def test_a_row_newer_than_the_read_is_not_overwritten(board: Ledger) -> None:
    await project(board, open_pull())
    answering(board, replace(pushed(), updated_at="2026-11-22T12:00:00Z"))
    assert (await refusal(board)).endswith(f"not the given {PUSHED}")
    row = await board.pull_request(REPO, 12)
    assert row is not None
    assert row.head_sha == HELD


@pytest.mark.parametrize("held", [True, False])
async def test_a_row_a_poll_moved_during_the_read_is_not_overwritten(
    board: Ledger, held: bool
) -> None:
    newer = "c" * 40
    if held:
        await project(board, open_pull())
    else:
        await project(board)

    async def read(_number: int, _given: str) -> ObservedPull | None:
        # The poll commits a later push, stamped with the same second as the answer.
        await project(board, open_pull(head=newer))
        return open_pull(head=PUSHED)

    board.read_open_pull = read
    with pytest.raises(LedgerError) as raised:
        await ready(board, pr=12, head=PUSHED)
    assert raised.value.code == "conflict"
    row = await board.run("system", lambda uow: uow.pull_request(REPO, 12))
    assert row is not None
    assert row.head_sha == newer


async def test_a_second_open_pr_on_the_branch_rolls_the_read_row_back(board: Ledger) -> None:
    await project(board, open_pull(13, head="d" * 40))
    answering(board, pushed())
    # The second run's reason rests on the row it rolled back, so the first one stands.
    assert (await refusal(board)).endswith(f"the projection has no PR #12 as of {AS_OF}")
    assert await board.pull_request(REPO, 12) is None


async def test_a_refused_read_returns_the_result_a_concurrent_retry_recorded(
    board: Ledger,
) -> None:
    await project(board, open_pull())
    calls: list[int] = []

    async def read(number: int, _given: str) -> ObservedPull | None:
        calls.append(number)
        if len(calls) == 1:
            return pushed()
        async with asyncio.timeout(5):
            await asyncio.wait([first])
        return None  # throttled, say

    board.read_open_pull = read
    first = asyncio.create_task(ready(board))
    second = asyncio.create_task(ready(board))
    accepted, retried = await asyncio.gather(first, second)
    assert calls == [12, 12]
    assert (accepted.replayed, retried.replayed) == (False, True)
    assert retried.result == accepted.result


async def test_bad_checklist_rows_roll_the_read_row_back(board: Ledger) -> None:
    await project(board, open_pull())
    answering(board, pushed())
    before = await board.head_seq()
    with pytest.raises(LedgerError, match="checklist step, owner and ref must be non-empty"):
        await ready(board, checklist=[{"step": " ", "owner": "fixture", "ref": "ref"}])
    assert await board.head_seq() == before
    row = await board.pull_request(REPO, 12)
    assert row is not None
    assert row.head_sha == HELD


async def test_an_active_checklist_rolls_the_read_row_back(board: Ledger) -> None:
    await project(board, open_pull())
    await ready(board, "first", head=HELD, checklist=STEPS)
    await project(board, replace(pushed(head=HELD), state="merged"))
    answering(board, pushed(13))
    before = await board.head_seq()
    with pytest.raises(LedgerError, match="already has an active checklist"):
        await ready(board, "second", pr=13)
    assert await board.head_seq() == before
    assert await board.pull_request(REPO, 13) is None


@pytest.mark.parametrize("answer", ["c" * 40, HELD])
async def test_a_fresh_read_with_another_head_says_the_given_head_is_wrong(
    board: Ledger, answer: str
) -> None:
    await project(board, open_pull())
    answering(board, pushed(head=answer))
    message = await refusal(board)
    assert f"GitHub's head for the PR is {answer}, so the given head is not its head" in message
    assert "projection is behind" not in message


@pytest.mark.parametrize("failure", ["unavailable", "raises"])
async def test_an_unavailable_read_asserts_no_reason(board: Ledger, failure: str) -> None:
    await project(board, open_pull())

    async def read(_number: int, _given: str) -> ObservedPull | None:
        if failure == "raises":
            raise RuntimeError("provider payload")
        return None

    board.read_open_pull = read
    message = await refusal(board)
    assert message.endswith(f"not the given {PUSHED}")
    assert "provider payload" not in message


async def test_a_wrong_pr_number_or_a_closed_pr_is_described(board: Ledger) -> None:
    asked: list[int] = []
    answering(board, None, asked)
    await project(board, open_pull(number=12))
    other = await refusal(board, pr=99, head=HELD)
    assert other.endswith(f"the projection has no PR #99 as of {AS_OF}")
    assert asked == [99]  # no row for it, so GitHub is asked
    await project(
        board, ObservedPull(12, BRANCH, HELD, REPO, "closed", "2026-11-22T12:00:09Z", "Fixture")
    )
    closed = await refusal(board, pr=12, head=HELD)
    assert closed.endswith(f"the projection holds PR #12 as closed as of {AS_OF}")
    assert asked == [99]  # a row that is not open is described from the projection


async def test_the_matching_head_is_still_accepted(board: Ledger) -> None:
    await project(board, open_pull())
    result = await board.execute(
        "worker:fixture", "lane_ready", "ok", {"lane": "lane", "pr": 12, "head_sha": HELD}
    )
    assert result.result["state"] == "ready"


def head_reader(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> GitHubDetailPoller:
    def client(_credential: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: answer))

    monkeypatch.setattr(github_details, "repository_client", client)
    return GitHubDetailPoller(
        ledger,
        FixedClock(),
        GitHubReadClient("https://api.github.com", REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )


def pull_json(state: str = "open", sha: str = PUSHED, number: int = 12) -> dict[str, Any]:
    return {
        "number": number,
        "state": state,
        "merged_at": None,
        "updated_at": "2026-11-22T12:00:09Z",
        "head": {"sha": sha, "ref": BRANCH, "repo": {"full_name": REPO}},
        "body": "Fixture",
    }


async def read_head(poller: GitHubDetailPoller, number: int, given: str) -> str | None:
    pull = await poller.read_open_pull(number, given)
    return pull.head_sha if pull is not None else None


async def test_the_daemon_reads_an_open_prs_current_head(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    poller = head_reader(board, monkeypatch, httpx.Response(200, json=pull_json()))
    assert await read_head(poller, 12, PUSHED) == PUSHED


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json=pull_json("closed")),
        httpx.Response(200, json=pull_json(sha="not-a-sha")),
        httpx.Response(200, json={"state": "open"}),
        httpx.Response(200, json=pull_json(number=13)),
        httpx.Response(404, json={"message": "Not Found"}),
        httpx.Response(500),
        httpx.Response(429, headers={"Retry-After": "30"}),
    ],
)
async def test_the_daemon_says_nothing_when_the_pr_is_not_an_open_readable_head(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    assert await read_head(head_reader(board, monkeypatch, answer), 12, PUSHED) is None


def counting_poller(
    board: Ledger,
    monkeypatch: pytest.MonkeyPatch,
    reads: list[int],
    gate: asyncio.Event | None = None,
) -> GitHubDetailPoller:
    async def answer(_request: httpx.Request) -> httpx.Response:
        reads.append(1)
        if gate is not None:
            await gate.wait()
        return httpx.Response(200, json=pull_json())

    def client(_credential: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    monkeypatch.setattr(github_details, "repository_client", client)
    return GitHubDetailPoller(
        board,
        FixedClock(),
        GitHubReadClient("https://api.github.com", REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )


async def test_a_retry_loop_is_not_answered_with_a_head_that_may_have_moved(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    poller = counting_poller(board, monkeypatch, reads)
    now = [100.0]
    monkeypatch.setattr(github_details, "monotonic", lambda: now[0])
    assert await read_head(poller, 12, PUSHED) == PUSHED
    # Inside the window nothing is read and nothing is asserted.
    assert [await read_head(poller, 12, PUSHED) for _ in range(3)] == [None] * 3
    assert len(reads) == 1
    now[0] += github_details.PULL_HEAD_CACHE_SECONDS + 1
    assert await read_head(poller, 12, PUSHED) == PUSHED
    assert len(reads) == 2


async def test_callers_that_arrive_during_a_read_share_it(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    gate = asyncio.Event()
    poller = counting_poller(board, monkeypatch, reads, gate)
    waiting = [asyncio.create_task(read_head(poller, 12, PUSHED)) for _ in range(4)]
    await asyncio.sleep(0.05)
    waiting[0].cancel()  # one caller giving up does not cancel the shared read
    gate.set()
    results = await asyncio.gather(*waiting, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[1:] == [PUSHED] * 3
    assert len(reads) == 1


async def test_two_open_prs_on_the_lanes_branch_are_not_called_a_head_mismatch(
    board: Ledger,
) -> None:
    await project(board, open_pull(12), open_pull(13, head="d" * 40))
    message = await refusal(board, pr=12, head=HELD)
    assert message.endswith(
        f"the projection has no single open PR on the lane's branch as of {AS_OF}"
    )
    assert "not the given" not in message


async def test_a_newly_pushed_head_gets_its_own_read_inside_the_throttle_window(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    poller = counting_poller(board, monkeypatch, reads)
    monkeypatch.setattr(github_details, "monotonic", lambda: 100.0)
    assert await read_head(poller, 12, "b" * 40) == PUSHED  # a refusal read, B
    assert await read_head(poller, 12, "b" * 40) is None  # the same head, throttled
    assert await read_head(poller, 12, "c" * 40) == PUSHED  # head C pushed since: fresh read
    assert len(reads) == 2


async def test_lane_ready_accepts_the_head_the_daemons_own_read_confirms(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    await project(board, open_pull())
    poller = head_reader(board, monkeypatch, httpx.Response(200, json=pull_json()))
    board.read_open_pull = poller.read_open_pull
    assert (await ready(board)).result["head_sha"] == PUSHED
    row = await board.pull_request(REPO, 12)
    assert row is not None
    assert (row.head_sha, row.complete) == (PUSHED, True)
