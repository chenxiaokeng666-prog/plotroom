"""lane_ready's refusal says what the projection holds, and that it is behind only when proven."""

import asyncio
from collections.abc import AsyncIterator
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
from plotroom.core.github import PULL_REQUESTS, ObservedPull, apply_pull_poll
from plotroom.core.ledger import Ledger

REPO = "fixture/repo"
BRANCH = "fixture-branch"
HELD = "a" * 40
PUSHED = "b" * 40
AS_OF = "2026-11-22T12:00:20Z"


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


async def refusal(ledger: Ledger, *, pr: int = 12, head: str = PUSHED) -> str:
    with pytest.raises(LedgerError) as raised:
        await ledger.execute(
            "worker:fixture", "lane_ready", "ready", {"lane": "lane", "pr": pr, "head_sha": head}
        )
    assert raised.value.code == "conflict"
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


async def test_a_fresh_read_with_the_given_head_says_the_projection_is_behind(
    board: Ledger,
) -> None:
    await project(board, open_pull())
    asked: list[int] = []

    async def read(number: int, _given: str) -> str | None:
        asked.append(number)
        return PUSHED

    board.read_pull_head = read
    message = await refusal(board)
    assert asked == [12]
    assert f"holds head {HELD} for PR #12 as of {AS_OF}" in message
    assert message.endswith(
        "GitHub has the given head, so the projection is behind; retry after a poll"
    )


@pytest.mark.parametrize("answer", ["c" * 40, HELD])
async def test_a_fresh_read_with_another_head_says_the_given_head_is_wrong(
    board: Ledger, answer: str
) -> None:
    await project(board, open_pull())

    async def read(_number: int, _given: str) -> str | None:
        return answer

    board.read_pull_head = read
    message = await refusal(board)
    assert f"GitHub's head for the PR is {answer}, so the given head is not its head" in message
    assert "projection is behind" not in message


@pytest.mark.parametrize("failure", ["unavailable", "raises"])
async def test_an_unavailable_read_asserts_no_reason(board: Ledger, failure: str) -> None:
    await project(board, open_pull())

    async def read(_number: int, _given: str) -> str | None:
        if failure == "raises":
            raise RuntimeError("provider payload")
        return None

    board.read_pull_head = read
    message = await refusal(board)
    assert message.endswith(f"not the given {PUSHED}")
    assert "provider payload" not in message


async def test_a_wrong_pr_number_or_a_closed_pr_is_described_without_a_read(
    board: Ledger,
) -> None:
    async def read(_number: int, _given: str) -> str | None:
        raise AssertionError("only a head mismatch is read")

    board.read_pull_head = read
    await project(board, open_pull(number=12))
    other = await refusal(board, pr=99, head=HELD)
    assert other.endswith(f"the projection has no PR #99 as of {AS_OF}")
    wrong = await refusal(board, pr=13, head=HELD)
    assert "has no PR #13" in wrong
    await project(
        board, ObservedPull(12, BRANCH, HELD, REPO, "closed", "2026-11-22T12:00:09Z", "Fixture")
    )
    closed = await refusal(board, pr=12, head=HELD)
    assert closed.endswith(f"the projection holds PR #12 as closed as of {AS_OF}")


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


def pull_json(state: str = "open", sha: str = PUSHED) -> dict[str, Any]:
    return {"state": state, "head": {"sha": sha, "ref": BRANCH}}


async def test_the_daemon_reads_an_open_prs_current_head(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    poller = head_reader(board, monkeypatch, httpx.Response(200, json=pull_json()))
    assert await poller.read_pull_head(12, PUSHED) == PUSHED


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json=pull_json("closed")),
        httpx.Response(200, json=pull_json(sha="not-a-sha")),
        httpx.Response(200, json={"state": "open"}),
        httpx.Response(404, json={"message": "Not Found"}),
        httpx.Response(500),
        httpx.Response(429, headers={"Retry-After": "30"}),
    ],
)
async def test_the_daemon_says_nothing_when_the_pr_is_not_an_open_readable_head(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    assert await head_reader(board, monkeypatch, answer).read_pull_head(12, PUSHED) is None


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
    assert await poller.read_pull_head(12, PUSHED) == PUSHED
    # Inside the window nothing is read and nothing is asserted.
    assert [await poller.read_pull_head(12, PUSHED) for _ in range(3)] == [None] * 3
    assert len(reads) == 1
    now[0] += github_details.PULL_HEAD_CACHE_SECONDS + 1
    assert await poller.read_pull_head(12, PUSHED) == PUSHED
    assert len(reads) == 2


async def test_callers_that_arrive_during_a_read_share_it(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    gate = asyncio.Event()
    poller = counting_poller(board, monkeypatch, reads, gate)
    waiting = [asyncio.create_task(poller.read_pull_head(12, PUSHED)) for _ in range(4)]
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
    assert await poller.read_pull_head(12, "b" * 40) == PUSHED  # a refusal read, B
    assert await poller.read_pull_head(12, "b" * 40) is None  # the same head, throttled
    assert await poller.read_pull_head(12, "c" * 40) == PUSHED  # head C pushed since: fresh read
    assert len(reads) == 2
