"""A PR far behind the default branch reaches an overlap verdict, and a comparison that cannot be
read says why, once, instead of staying silently incomplete."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.pull_comparison import fetch_pull_comparison
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import REFUSED, UNREADABLE, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import GatePolicy, evaluate_gate
from plotroom.core.merge_overlap import PULL_COMPARISON
from test_github_details import API, FIRST, MAIN_SHA, NOW, REPO, SECOND, Fixture, status
from test_merge_gate_main import POLICY
from test_merge_gate_rule2 import CHECKED_AT
from test_merge_gate_rule5 import SNAPSHOT

HEAD, BASE, TIP, NEXT, LATER_TIP = (value * 40 for value in "abcde")
PULL_ONLY = "pull-only.py"
UPDATED = format_time(FixedClock().now())
CAP_MESSAGE = "3000-file compare cap"


class Server:
    """Serves a PR whose merge base is `main_files` files behind the main tip."""

    def __init__(self, main_files: int = 302, overlap: str = "both.py") -> None:
        self.names = [overlap, *(f"main/{i:04d}.py" for i in range(main_files - 1))]
        self.pull_names = [overlap, PULL_ONLY]
        self.main_status = "ahead"
        self.drift_from_page = 0
        self.moved_head = False
        self.broken_main = False
        self.head = HEAD
        self.tip = TIP
        self.requests: list[str] = []

    def pages(self, left: str, right: str) -> list[int]:
        return [
            int(request.split("page=")[1])
            for request in self.requests
            if request.startswith(f"/compare/{left}...{right}?")
        ]

    def compare(self, request: httpx.Request, path: str) -> httpx.Response:
        left, _, right = path.removeprefix("/compare/").partition("...")
        page = int(request.url.params["page"])
        if left == self.head and right == self.tip:
            body: dict[str, Any] = {"status": "diverged", "files": []}
        elif left == BASE and right == self.head:
            body = {"status": "ahead", "files": [file(name) for name in self.pull_names]}
        else:
            assert (left, right) == (BASE, self.tip), path
            body = {
                "status": self.main_status,
                "files": [file(name) for name in self.names[(page - 1) * 300 : page * 300]],
            }
        drifted = self.drift_from_page and page >= self.drift_from_page
        return httpx.Response(
            200,
            json={
                **body,
                "base_commit": {"sha": left},
                "merge_base_commit": {"sha": NEXT if drifted else BASE},
            },
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        self.requests.append(
            f"{path}?page={request.url.params['page']}" if "page" in request.url.params else path
        )
        if path.startswith("/compare/"):
            return self.compare(request, path)
        if path == "/pulls/7":
            return httpx.Response(
                200,
                json={
                    "state": "open",
                    "updated_at": UPDATED,
                    "head": {
                        "sha": NEXT if self.moved_head else self.head,
                        "repo": {"full_name": REPO},
                        "ref": "work",
                    },
                    "base": {"ref": "main", "repo": {"full_name": REPO}},
                },
            )
        assert path == "/branches/main", path
        return httpx.Response(200, json={"commit": {"sha": self.tip}})

    def compares(self) -> int:
        return sum(request.startswith("/compare/") for request in self.requests)


def file(name: str) -> dict[str, str]:
    return {"filename": name, "status": "modified"}


async def read(server: Server, previous: Any = None, tip: str | None = None) -> Any:
    pull = PullRequest(REPO, 7, "work", HEAD, REPO, "open", UPDATED, UPDATED, True, 1)
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.handle)) as client:
        return await fetch_pull_comparison(
            api, client, "fixture", pull, "main", tip or server.tip, previous
        )


async def test_main_far_past_the_merge_base_is_read_across_pages() -> None:
    server = Server(main_files=302)
    result = await read(server)
    assert result.complete
    assert server.pages(BASE, TIP) == [1, 2]
    assert result.attributes["main_paths"] == sorted(server.names)
    assert result.attributes["pull_paths"] == sorted(server.pull_names)
    assert "unreadable" not in result.attributes


@pytest.mark.parametrize(("count", "pages"), [(300, [1, 2]), (600, [1, 2, 3]), (299, [1])])
async def test_a_full_page_asks_for_the_next_and_a_short_or_empty_one_ends_the_list(
    count: int, pages: list[int]
) -> None:
    server = Server(main_files=count)
    result = await read(server)
    assert result.complete
    assert server.pages(BASE, TIP) == pages
    assert len(result.attributes["main_paths"]) == count


async def test_files_cap_is_recorded_and_not_reread_until_head_or_tip_moves() -> None:
    server = Server(main_files=5000)
    result = await read(server)
    assert not result.complete
    assert result.attributes["unreadable"] == "files_cap"
    assert result.attributes["head_sha"] == HEAD
    assert result.attributes["main_tip"] == TIP
    assert server.pages(BASE, TIP) == list(range(1, 11))

    server.requests.clear()
    again = await read(server, result)
    assert not again.complete
    assert again.attributes["unreadable"] == "files_cap"
    assert server.requests == []

    # A new main tip is a new comparison.
    server.tip = LATER_TIP
    server.names = server.names[:10]
    moved = await read(server, again)
    assert moved.complete
    assert server.pages(BASE, LATER_TIP) == [1]


async def test_not_ahead_is_recorded_and_not_reread_until_head_or_tip_moves() -> None:
    server = Server()
    server.main_status = "diverged"
    result = await read(server)
    assert not result.complete
    assert result.attributes["unreadable"] == "not_ahead"

    server.requests.clear()
    assert (await read(server, result)).attributes["unreadable"] == "not_ahead"
    assert server.requests == []

    server.main_status = "ahead"
    server.tip = LATER_TIP
    assert (await read(server, result)).complete


async def test_pages_that_disagree_on_the_merge_base_are_moved_and_retried() -> None:
    server = Server(main_files=302)
    server.drift_from_page = 2
    result = await read(server)
    assert not result.complete
    assert result.attributes["unreadable"] == "moved"

    server.requests.clear()
    server.drift_from_page = 0
    retried = await read(server, result)
    assert retried.complete
    assert server.pages(BASE, TIP) == [1, 2]


async def test_a_head_that_moves_during_the_read_is_moved_and_then_settles() -> None:
    server = Server()
    server.moved_head = True
    result = await read(server)
    assert not result.complete
    assert result.attributes["unreadable"] == "moved"

    server.requests.clear()
    server.moved_head = False
    retried = await read(server, result)
    assert retried.complete
    assert server.pages(BASE, TIP) == [1, 2]


async def test_a_complete_result_for_the_same_head_and_tip_is_not_reread() -> None:
    server = Server()
    first = await read(server)
    assert first.complete
    server.requests.clear()
    second = await read(server, first)
    assert second.complete
    assert server.requests == ["/pulls/7", "/branches/main"]


@dataclass
class Rig:
    server: Server
    provider: Fixture
    ledger: Ledger
    pulls: GitHubPoller
    details: GitHubDetailPoller
    client: httpx.AsyncClient
    clock: FixedClock

    async def poll(self) -> None:
        self.clock.advance(1)
        await self.details.poll(self.client)

    async def reasons(self) -> dict[str, str]:
        verdict = await self.ledger.merge_gate("clerk", 4)
        return {reason.code: reason.detail for reason in verdict.reasons}

    async def comparison(self) -> Any:
        return await self.ledger.github_resource(REPO, PULL_COMPARISON, "4")


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and "comparison unreadable" in record.getMessage()
    ]


@asynccontextmanager
async def rig(tmp_path: Path, server: Server) -> AsyncGenerator[Rig]:
    """The detail poller against a PR (number 4) that changes old.py, with a trunk to compare."""
    provider = Fixture()
    provider.step = 1
    provider.resolve_last_thread = True
    server.head, server.tip = FIRST, MAIN_SHA
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(),
        clock,
        github_repository=REPO,
        merge_gate_policy=GatePolicy(1, ci_workflow="ci.yml"),
    )
    ledger.start()

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/pulls/4":
            pull: dict[str, Any] = provider.handle(request).json()
            pull["base"] = {"ref": "trunk", "sha": MAIN_SHA, "repo": {"full_name": REPO}}
            if server.moved_head:
                pull["head"] = {**pull["head"], "sha": NEXT}
            pull.update(body="", commits=1)
            return httpx.Response(200, json=pull)
        if path == "/pulls/4/commits":
            commits = [{"sha": FIRST, "commit": {"message": "Refs"}}]
            return httpx.Response(200, json=commits)
        if path == "/actions/workflows/ci.yml/runs":
            run = {
                **status(50, "ci", "success"),
                "head_sha": MAIN_SHA,
                "head_branch": "trunk",
                "run_attempt": 1,
                "created_at": NOW,
                "workflow_id": 20,
                "event": "push",
                "repository": {"full_name": REPO},
                "head_repository": {"full_name": REPO},
            }
            return httpx.Response(200, json={"total_count": 1, "workflow_runs": [run]})
        if path == "/actions/runs/50/attempts/1/jobs":
            jobs = [status(70, "image", "success")]
            return httpx.Response(200, json={"total_count": 1, "jobs": jobs})
        if path == f"/commits/{FIRST}/check-runs":
            return httpx.Response(
                200, json={"total_count": 1, "check_runs": [status(15, "lint", "success")]}
            )
        if path.startswith("/compare/"):
            return server.handle(request)
        if path == "/branches/trunk":
            if server.broken_main:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"commit": {"sha": MAIN_SHA}})
        return provider.handle(request)

    server.pull_names = ["old.py"]
    server.names[0] = "old.py"
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    pulls = GitHubPoller(ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1)
    details = GitHubDetailPoller(
        ledger, clock, GitHubReadClient(API, REPO), credential, ci_workflow="ci.yml"
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await pulls.poll(client)
            yield Rig(server, provider, ledger, pulls, details, client, clock)
    finally:
        await ledger.stop()
        await store.close()


async def test_gate_reaches_an_overlap_verdict_when_main_is_far_past_the_merge_base(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, Server(main_files=302)) as r:
        await r.poll()
        comparison = await r.comparison()
        assert comparison.complete
        reasons = await r.reasons()
        assert "overlap_unreadable" not in reasons
        assert "old.py" in reasons["stale_ci"]


async def test_files_cap_logs_once_names_the_cause_and_stops_requesting(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    async with rig(tmp_path, Server(main_files=5000)) as r:
        await r.poll()
        first = r.server.compares()
        assert first > 0
        comparison = await r.comparison()
        assert not comparison.complete
        assert comparison.attributes["unreadable"] == "files_cap"
        reason = (await r.reasons())["overlap_unreadable"]
        assert reason.startswith("could not compare the PR with the default branch: ")
        assert CAP_MESSAGE in reason
        assert len(warnings(caplog)) == 1
        assert "files_cap" in warnings(caplog)[0]

        await r.poll()
        await r.poll()
        assert r.server.compares() == first
        assert len(warnings(caplog)) == 1
        assert CAP_MESSAGE in (await r.reasons())["overlap_unreadable"]


async def test_not_ahead_logs_once_and_names_the_cause(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    server = Server()
    server.main_status = "diverged"
    async with rig(tmp_path, server) as r:
        await r.poll()
        await r.poll()
        assert len(warnings(caplog)) == 1
        assert "not_ahead" in warnings(caplog)[0]
        assert (
            "not report the compared commit as ahead" in (await r.reasons())["overlap_unreadable"]
        )


async def test_a_head_that_moved_during_the_read_is_retried_and_completes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    server = Server()
    async with rig(tmp_path, server) as r:
        server.moved_head = True
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == "moved"
        assert "moved" in (await r.reasons())["overlap_unreadable"]
        await r.poll()
        assert len(warnings(caplog)) == 1

        server.moved_head = False
        await r.poll()
        comparison = await r.comparison()
        assert comparison.complete
        assert "unreadable" not in comparison.attributes
        reasons = await r.reasons()
        assert "overlap_unreadable" not in reasons
        assert "stale_ci" in reasons


async def test_a_changed_cause_updates_the_record_and_logs_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    server = Server(main_files=302)
    async with rig(tmp_path, server) as r:
        server.moved_head = True
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == "moved"
        server.moved_head = False
        # Main grows past the cap before the retry.
        server.names = [*server.names, *(f"more/{i:05d}.py" for i in range(5000))]
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == "files_cap"
        causes = warnings(caplog)
        assert len(causes) == 2
        assert "moved" in causes[0]
        assert "files_cap" in causes[1]
        assert CAP_MESSAGE in (await r.reasons())["overlap_unreadable"]


@pytest.mark.parametrize("cause", ["files_cap", "not_ahead"])
async def test_a_standing_cause_is_retried_when_the_pull_head_moves(
    tmp_path: Path, cause: str
) -> None:
    server = Server(main_files=5000 if cause == "files_cap" else 302)
    if cause == "not_ahead":
        server.main_status = "diverged"
    async with rig(tmp_path, server) as r:
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == cause
        before = server.compares()
        await r.poll()
        assert server.compares() == before

        r.provider.step = 2
        server.head = SECOND
        await r.pulls.poll(r.client)
        await r.poll()
        assert server.compares() > before
        comparison = await r.comparison()
        assert comparison.attributes["unreadable"] == cause
        assert comparison.attributes["head_sha"] == SECOND


async def test_an_unreadable_pass_with_main_incomplete_between_two_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    async with rig(tmp_path, Server(main_files=5000)) as r:
        await r.poll()
        assert len(warnings(caplog)) == 1
        r.server.broken_main = True
        await r.poll()
        r.server.broken_main = False
        await r.poll()
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == "files_cap"
        assert len(warnings(caplog)) == 1


async def refresh(r: Rig, read: Any, pull: PullRequest | None = None) -> Any:
    return await r.details._refresh(PULL_COMPARISON, "4", read, pull=pull)  # pyright: ignore[reportPrivateUsage]


async def test_a_bare_incomplete_result_drops_a_stored_cause_and_is_not_skipped_later(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, Server(main_files=5000)) as r:
        await r.poll()
        assert (await r.comparison()).attributes["unreadable"] == "files_cap"
        stored = await r.ledger.pull_request(REPO, 4)
        assert stored is not None
        api = GitHubReadClient(API, REPO)

        async def read(previous: GitHubResource | None) -> GitHubResource:
            # No head repository: the read gives up before any request, as for a closed PR.
            return await fetch_pull_comparison(
                api, r.client, "fixture", replace(stored, head_repository=None), "trunk",
                MAIN_SHA, previous,
            )  # fmt: skip

        await refresh(r, read, stored)
        row = await r.comparison()
        assert not row.complete
        assert row.attributes.get("unreadable") is None
        assert "unreadable" in row.attributes
        before = r.server.compares()
        await r.poll()
        assert r.server.compares() > before


async def test_a_successful_read_clears_nothing_by_name(tmp_path: Path) -> None:
    async with rig(tmp_path, Server()) as r:
        await r.poll()
        stale = GitHubResource(
            (),
            complete=False,
            attributes={REFUSED: {"status": 403, "endpoint": "/x"}, UNREADABLE: "files_cap"},
        )
        await r.ledger.run(
            "system", lambda uow: uow.save_github_resource(REPO, PULL_COMPARISON, "4", stale)
        )

        async def done(_: GitHubResource | None) -> GitHubResource:
            return GitHubResource((), attributes={"marker": 1})

        await refresh(r, done)
        row = await r.comparison()
        assert row.complete
        assert row.attributes == {"marker": 1}


async def test_an_incomplete_result_with_its_own_cause_keeps_it_and_drops_the_refusal(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, Server()) as r:
        await r.poll()
        stale = GitHubResource(
            (), complete=False, attributes={REFUSED: {"status": 403, "endpoint": "/x"}}
        )
        await r.ledger.run(
            "system", lambda uow: uow.save_github_resource(REPO, PULL_COMPARISON, "4", stale)
        )

        async def moved(_: GitHubResource | None) -> GitHubResource:
            return GitHubResource((), complete=False, attributes={UNREADABLE: "moved"})

        await refresh(r, moved)
        row = await r.comparison()
        assert row.attributes[UNREADABLE] == "moved"
        assert row.attributes[REFUSED] is None


def unreadable_snapshot(**changes: Any) -> Any:
    assert SNAPSHOT.comparison is not None
    attributes = {"unreadable": "files_cap", "head_sha": FIRST, "main_tip": MAIN_SHA}
    comparison = replace(
        SNAPSHOT.comparison, complete=False, attributes={**attributes, **changes.pop("pins", {})}
    )
    return replace(SNAPSHOT, comparison=comparison, **changes)


def overlap_detail(snapshot: Any) -> str:
    verdict = evaluate_gate(snapshot, POLICY, CHECKED_AT)
    [reason] = [r for r in verdict.reasons if r.code == "overlap_unreadable"]
    return reason.detail


def test_the_gate_names_the_cause_recorded_for_this_head_and_tip() -> None:
    assert CAP_MESSAGE in overlap_detail(unreadable_snapshot())


@pytest.mark.parametrize("pins", [{"head_sha": SECOND}, {"main_tip": "9" * 40}])
def test_the_gate_ignores_a_cause_recorded_for_another_head_or_tip(pins: dict[str, str]) -> None:
    detail = overlap_detail(unreadable_snapshot(pins=pins))
    assert detail == "could not compare the PR with the default branch"


def test_the_gate_does_not_name_the_cause_when_main_is_the_reason() -> None:
    assert SNAPSHOT.main is not None
    stale = replace(SNAPSHOT.main, as_of=format_time(CHECKED_AT - timedelta(days=1)))
    detail = overlap_detail(unreadable_snapshot(main=stale))
    assert detail == "could not compare the PR with the default branch"
