"""A pending checklist survives a default-branch merge, and a dropped one is an open item."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import details as github_details
from plotroom.adapters.github.budget import RateBudget, RateFloor
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import DETAILS, PULL_REQUESTS, RATE_FLOOR, FetchRetry, ObservedPull
from plotroom.core.ledger import Ledger
from plotroom.core.next_items import Item

REPO = "fixture/repo"
BRANCH = "fixture-branch"
OLD, NEW, MAIN, OTHER, LATER = (letter * 40 for letter in "abcde")
AS_OF = "2026-11-22T12:00:20Z"
DROPPED = "checklist_dropped"
STEPS = [
    {"step": "Verify checks", "owner": "fixture", "ref": "ci://checks"},
    {"step": "Record evidence", "owner": "fixture", "ref": "ticket://evidence"},
]


def changed(
    name: str,
    blob: str = "1",
    patch: str | None = "@@ -1 +1,2 @@\n context\n+from the PR",
    status: str = "modified",
    previous: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {"filename": name, "status": status, "sha": blob * 40}
    if patch is not None:
        row["patch"] = patch
    if previous is not None:
        row["previous_filename"] = previous
    return row


@dataclass
class Provider:
    """GitHub as an update-behind merge of ``MAIN`` into a PR at ``OLD`` leaves it."""

    parents: list[str] = field(default_factory=lambda: [OLD, MAIN])
    on_default: bool = True
    pr_files: list[dict[str, Any]] = field(
        default_factory=lambda: [changed("pr.py"), changed("both.py", "2")]
    )
    main_files: list[dict[str, Any]] = field(
        default_factory=lambda: [changed("main.py", "4"), changed("both.py", "5")]
    )
    # What the new head changes against MAIN: the PR's changes, moved down by main's.
    new_files: list[dict[str, Any]] = field(
        default_factory=lambda: [
            changed("pr.py"),
            changed("both.py", "3", "@@ -9 +9,2 @@\n other context\n+from the PR"),
        ]
    )
    failure: httpx.Response | None = None
    delay: float = 0
    paths: list[str] = field(default_factory=lambda: list[str]())

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        self.paths.append(path)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.failure is not None:
            return self.failure
        if path == "":
            return httpx.Response(200, json={"default_branch": "trunk"})
        if path == f"/git/commits/{NEW}":
            return httpx.Response(
                200, json={"sha": NEW, "parents": [{"sha": p} for p in self.parents]}
            )
        if path == f"/compare/{MAIN}...trunk":
            return self._compare(MAIN, MAIN if self.on_default else OTHER, [])
        if path == f"/compare/{MAIN}...{OLD}":
            return self._compare(MAIN, OTHER, self.pr_files)
        if path == f"/compare/{OLD}...{MAIN}":
            return self._compare(OLD, OTHER, self.main_files)
        if path == f"/compare/{MAIN}...{NEW}":
            return self._compare(MAIN, MAIN, self.new_files)
        return httpx.Response(404, json={"message": "Not Found"})

    @staticmethod
    def _compare(base: str, merge_base: str, files: list[dict[str, Any]]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "base_commit": {"sha": base},
                "merge_base_commit": {"sha": merge_base},
                "status": "ahead" if base == merge_base else "diverged",
                "files": files,
            },
        )


@pytest.fixture
async def board(tmp_path: Path) -> AsyncIterator[Ledger]:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"fixture", "peer"}), github_repository=REPO),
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


def observed(head: str = OLD, state: str = "open", seconds: int = 1) -> ObservedPull:
    return ObservedPull(
        12,
        BRANCH,
        head,
        REPO,
        state,  # pyright: ignore[reportArgumentType]
        f"2026-11-22T12:00:{seconds:02d}Z",
        "Fixture",
    )


async def poll(ledger: Ledger, *pulls: ObservedPull) -> None:
    baseline = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.commit_github_pull_poll(REPO, baseline, pulls, AS_OF)


async def ready(ledger: Ledger, request: str = "ready", head: str = OLD, **extra: Any) -> None:
    args = {"lane": "lane", "pr": 12, "head_sha": head, "checklist": STEPS, **extra}
    await ledger.execute("worker:fixture", "lane_ready", request, args)


async def pending(ledger: Ledger) -> None:
    await poll(ledger, observed())
    await ready(ledger)


async def lane(ledger: Ledger) -> dict[str, Any]:
    summary, *_ = await ledger.snapshot_summary("orchestrator", checklist_lane="lane")
    return summary[3][0].render()


async def dropped(ledger: Ledger) -> list[Item]:
    _, items = await ledger.read_next("orchestrator", 0, 100)
    return [item for item in items if item.kind == DROPPED]


def adapter(
    ledger: Ledger,
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    budget: RateBudget | None = None,
) -> GitHubDetailPoller:
    def client(_credential: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(provider.handle))

    monkeypatch.setattr(github_details, "repository_client", client)
    return GitHubDetailPoller(
        ledger,
        FixedClock(),
        GitHubReadClient("https://api.github.com", REPO, budget),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )


def wire(
    ledger: Ledger,
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    budget: RateBudget | None = None,
) -> None:
    ledger.read_head_merge = adapter(ledger, monkeypatch, provider, budget).read_head_merge


async def assert_carried(ledger: Ledger) -> None:
    row = await lane(ledger)
    assert (row["state"], row["pr"], row["head_sha"]) == ("ready", 12, NEW)
    checklist = row["checklist"]
    assert (checklist["state"], checklist["head_sha"]) == ("pending", NEW)
    assert [step["step"] for step in checklist["steps"]] == [step["step"] for step in STEPS]
    assert await dropped(ledger) == []


async def assert_dropped(ledger: Ledger, head: str = NEW) -> Item:
    row = await lane(ledger)
    assert row["state"] == "active"
    assert "checklist" not in row
    (item,) = await dropped(ledger)
    assert (item.role, item.subject_ref) == ("orchestrator", "lane")
    assert item.context == {
        "lane": "lane",
        "pr": 12,
        "head_sha": OLD,
        "new_head_sha": head,
        "steps": STEPS,
    }
    return item


async def test_an_update_behind_merge_carries_the_pending_checklist_forward(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = Provider()
    wire(board, monkeypatch, provider)
    await pending(board)
    assert provider.paths == []  # an unmoved head asks nothing
    await poll(board, observed(NEW, seconds=2))
    await assert_carried(board)
    asked = len(provider.paths)
    await poll(board, observed(NEW, seconds=2))
    assert len(provider.paths) == asked  # the checklist is at NEW: nothing left to ask

    await poll(board, observed(NEW, "merged", seconds=3))
    row = await lane(board)
    assert (row["state"], row["checklist"]["state"], row["checklist"]["head_sha"]) == (
        "active",
        "active",
        NEW,
    )


async def test_a_merge_first_seen_already_merged_activates_the_checklist_at_the_new_head(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(board, monkeypatch, Provider())
    await pending(board)
    await poll(board, observed(NEW, "merged", seconds=2))
    row = await lane(board)
    assert (row["state"], row["pr"], row["head_sha"]) == ("active", 12, NEW)
    assert (row["checklist"]["state"], row["checklist"]["head_sha"]) == ("active", NEW)
    assert await dropped(board) == []


@pytest.mark.parametrize("status", ["added", "modified", "removed"])
async def test_a_change_both_sides_made_alike_does_not_drop_the_checklist(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    provider = Provider()
    # The merged commit already holds it, so the new head shows no change to the file.
    provider.pr_files.append(changed("same.py", "7", status=status))
    provider.main_files.append(changed("same.py", "7", status=status))
    wire(board, monkeypatch, provider)
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_carried(board)


async def test_a_walk_page_carries_the_checklist_too(board: Ledger) -> None:
    async def merge_only(_before: str, _after: str) -> bool:
        return True

    board.read_head_merge = merge_only
    await pending(board)
    baseline = await board.fetch_cursor(REPO, PULL_REQUESTS)
    assert await board.commit_github_pull_page(
        REPO,
        baseline,
        (observed(NEW, seconds=2),),
        AS_OF,
        first=False,
        final=False,
        progress=None,
        cursor=None,
    )
    await assert_carried(board)


@pytest.mark.parametrize(
    "parents", [[OLD], [OTHER], [OTHER, MAIN], [MAIN, OLD], [OLD, MAIN, OTHER]]
)
async def test_a_push_or_rebase_drops_the_checklist_with_an_item(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, parents: list[str]
) -> None:
    wire(board, monkeypatch, Provider(parents=parents))
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)


def _extra_file(provider: Provider) -> None:
    provider.new_files.append(changed("added-in-the-merge.py", "6"))


def _missing_file(provider: Provider) -> None:
    del provider.new_files[0]


def _other_blob(provider: Provider) -> None:
    provider.new_files[0] = changed("pr.py", "6")


def _other_status(provider: Provider) -> None:
    provider.new_files[0] = changed("pr.py", status="added")


def _other_lines(provider: Provider) -> None:
    provider.new_files[1] = changed("both.py", "3", "@@ -9 +9,2 @@\n context\n+something else")


def _no_patch(provider: Provider) -> None:
    provider.new_files[1] = changed("both.py", "3", None)


def _renamed_on_main(provider: Provider) -> None:
    provider.main_files.append(changed("moved.py", status="renamed", previous="pr.py"))


def _capped(provider: Provider) -> None:
    provider.main_files.extend(changed(f"main/{index}.py") for index in range(298))


@pytest.mark.parametrize(
    "change",
    [
        _extra_file,
        _missing_file,
        _other_blob,
        _other_status,
        _other_lines,
        _no_patch,
        _renamed_on_main,
        _capped,
    ],
)
async def test_a_merge_that_adds_something_or_cannot_be_decided_drops_the_checklist(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, change: Any
) -> None:
    provider = Provider()
    change(provider)
    wire(board, monkeypatch, provider)
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)


async def test_a_merge_of_a_commit_off_the_default_branch_drops_the_checklist(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(board, monkeypatch, Provider(on_default=False))
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, json={"message": "Not Found"}),
        httpx.Response(500),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(429, headers={"Retry-After": "30"}),
    ],
)
async def test_an_unreadable_commit_drops_the_checklist_and_the_poll_still_commits(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    wire(board, monkeypatch, Provider(failure=answer))
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)
    if answer.status_code == 429:
        # The commit of the poll that hit the limit does not report GitHub healthy.
        assert board.github_error == "GitHub rate limit reached"
        assert (await board.snapshot_observation("orchestrator"))[-1] == board.github_error


async def test_a_read_that_times_out_drops_the_checklist(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_details, "HEAD_MERGE_READ_TIMEOUT", 0.05, raising=False)
    wire(board, monkeypatch, Provider(delay=1))
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)


@pytest.mark.parametrize("resource", [DETAILS, RATE_FLOOR])
async def test_a_held_read_spends_nothing_and_drops_the_checklist(
    board: Ledger, monkeypatch: pytest.MonkeyPatch, resource: str
) -> None:
    provider = Provider()
    wire(board, monkeypatch, provider, RateBudget(FixedClock(), RateFloor(count=1000)))
    await pending(board)
    until = format_time(FixedClock().now() + timedelta(hours=1))
    await board.run(
        "system", lambda uow: uow.save_fetch_retry(REPO, resource, FetchRetry(until, 60))
    )
    await poll(board, observed(NEW, seconds=2))
    assert provider.paths == []
    await assert_dropped(board)


async def test_the_read_is_counted_under_its_own_name(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = Provider()
    budget = RateBudget(FixedClock(), RateFloor(count=0))
    wire(board, monkeypatch, provider, budget)
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    assert budget.take_spend() == {"read_head_merge": len(provider.paths)}


@pytest.mark.parametrize("hook", ["none", "raises", "no"])
async def test_without_a_confirmation_the_checklist_is_dropped(board: Ledger, hook: str) -> None:
    async def read(_before: str, _after: str) -> bool:
        if hook == "raises":
            raise RuntimeError("provider payload")
        return False

    if hook != "none":
        board.read_head_merge = read
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)


async def test_moved_checklists_are_read_concurrently(board: Ledger) -> None:
    peer = "peer-branch"
    await board.execute(
        "orchestrator",
        "lane_start",
        "start-peer",
        {"lane": "peer", "worker": "peer", "branch": peer, "work_items": []},
    )
    second = replace(observed(LATER), number=13, branch=peer)
    await poll(board, observed(), second)
    await ready(board)
    await board.execute(
        "orchestrator",
        "lane_ready",
        "ready-peer",
        {"lane": "peer", "pr": 13, "head_sha": LATER, "checklist": STEPS},
    )
    started: list[str] = []
    both = asyncio.Event()

    async def read(before: str, _after: str) -> bool:
        started.append(before)
        if len(started) == 2:
            both.set()
        async with asyncio.timeout(2):
            await both.wait()  # reads in turn would never see the second one start
        if before == LATER:
            raise RuntimeError("unreadable")
        return True

    board.read_head_merge = read
    await poll(board, observed(NEW, seconds=2), replace(second, head_sha=OTHER, updated_at=AS_OF))
    assert (await lane(board))["checklist"]["head_sha"] == NEW
    assert [item.subject_ref for item in await dropped(board)] == ["peer"]


async def test_the_hook_runs_outside_the_writers_transaction(board: Ledger) -> None:
    asked: list[tuple[str, str]] = []

    async def read(before: str, after: str) -> bool:
        asked.append((before, after))
        # A write from inside the writer's work would be refused as re-entrant.
        await board.run("system", lambda uow: uow.find_checklist("lane"))
        return True

    board.read_head_merge = read
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    assert asked == [(OLD, NEW)]
    await assert_carried(board)


async def test_a_lane_archived_while_github_is_read_stays_archived(board: Ledger) -> None:
    async def read(_before: str, _after: str) -> bool:
        await board.execute("orchestrator", "lane_archive", "archive", {"lane": "lane"})
        return True

    board.read_head_merge = read
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    assert await dropped(board) == []
    assert (await board.snapshot_board("orchestrator"))[0][3] == []


async def test_a_close_without_a_new_head_raises_no_item(board: Ledger) -> None:
    await pending(board)
    await poll(board, observed(state="closed", seconds=2))
    assert "checklist" not in await lane(board)
    assert await dropped(board) == []


async def test_a_second_head_move_after_a_carry_names_the_latest_heads(
    board: Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(board, monkeypatch, Provider())
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await poll(board, observed(LATER, seconds=3))
    (item,) = await dropped(board)
    assert (item.context["head_sha"], item.context["new_head_sha"]) == (NEW, LATER)


async def test_declaring_a_new_checklist_clears_the_item(board: Ledger) -> None:
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    item = await assert_dropped(board)
    await board.execute(
        "worker:fixture", "lane_ready", "bare", {"lane": "lane", "pr": 12, "head_sha": NEW}
    )
    assert [open_item.id for open_item in await dropped(board)] == [item.id]
    await ready(board, "again", NEW)
    assert await dropped(board) == []


async def test_the_item_can_be_acknowledged(board: Ledger) -> None:
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    item = await assert_dropped(board)
    await board.execute("orchestrator", "ack", "ack", {"item": item.id})
    assert await dropped(board) == []


async def test_archiving_the_lane_clears_the_item(board: Ledger) -> None:
    await pending(board)
    await poll(board, observed(NEW, seconds=2))
    await assert_dropped(board)
    await board.execute("orchestrator", "lane_archive", "archive", {"lane": "lane"})
    assert await dropped(board) == []
