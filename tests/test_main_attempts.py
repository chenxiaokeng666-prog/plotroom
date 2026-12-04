"""An earlier attempt of a rerun is read until it finishes, and a failed one is seen."""

from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github.ci import fetch_main
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import FLAKE_EVENT
from test_github_details import API, LATER, MAIN_SHA, NOW, REPO, Fixture, status
from test_merge_flakes import check

# The rerun's commit is behind the branch tip, whose checks every poll reads anyway.
RUN_SHA = "9" * 40


class Rerun(Fixture):
    """Main's run 50: attempt 1 fails, attempt 2 passes."""

    def __init__(self, *, event: str = "push", gone: bool = False, newer: bool = False) -> None:
        super().__init__()
        self.newer = newer  # a later commit's run, so the rerun's is no longer the newest
        self.event = event
        self.gone = gone
        self.attempt = 2
        self.first = "failure"

    def run(self, attempt: int, conclusion: str | None) -> dict[str, Any]:
        return {
            **status(50, "ci", conclusion),
            "head_sha": RUN_SHA,
            "head_branch": "trunk",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "event": self.event,
            "workflow_id": 40,
            "run_attempt": attempt,
            "created_at": NOW,
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        first: str | None = None if self.first == "running" else self.first
        listed = self.run(self.attempt, "success" if self.attempt == 2 else first)
        checks = [
            {**check(301, "unit", "failure", RUN_SHA, 0), "completed_at": NOW},
            check(302, "unit", "success", RUN_SHA, 0),
        ]
        later = {**self.run(1, "success"), "id": 60, "head_sha": MAIN_SHA, "created_at": LATER}
        responses: dict[str, Any] = {
            "/actions/runs": {"workflow_runs": [later, listed] if self.newer else [listed]},
            "/actions/runs/60/attempts/1/jobs": {"jobs": [self.job(3, 303, "success")]},
            "/actions/runs/50/attempts/1": self.run(1, first),
            "/actions/runs/50/attempts/1/jobs": {"jobs": [self.job(1, 301, first)]},
            "/actions/runs/50/attempts/2/jobs": {"jobs": [self.job(2, 302, "success")]},
            f"/commits/{RUN_SHA}/check-runs": {"check_runs": checks, "total_count": 2},
        }
        if path == "/actions/runs/50/attempts/1" and self.gone:
            self.requests.append(path)
            return httpx.Response(404)
        if path in responses:
            self.requests.append(path)
            return httpx.Response(200, json=responses[path])
        return super().handle(request)

    @staticmethod
    def job(identifier: int, check_id: int, conclusion: str | None) -> dict[str, Any]:
        return {
            **status(identifier, "unit", conclusion),
            "check_run_url": f"{API}/repos/{REPO}/check-runs/{check_id}",
        }


def attempts(fixture: Rerun) -> int:
    return fixture.requests.count("/actions/runs/50/attempts/1")


@pytest.mark.parametrize("current", [1, 2])
async def test_a_cached_unfinished_attempt_is_read_again(current: int) -> None:
    fixture = Rerun()
    fixture.attempt, fixture.first = 1, "running"
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        running = await fetch_main(api, client, "fixture", (), None)
        assert running.records[0].fields["status"] != "completed"
        fixture.attempt, fixture.first = 2, "failure"
        rerun = await fetch_main(api, client, "fixture", (), running)
        by_key = {run.key: run for run in rerun.records}
        assert by_key["50/1"].fields["conclusion"] == "failure"
        assert attempts(fixture) == 1
        await fetch_main(api, client, "fixture", (), rerun)
        assert attempts(fixture) == 1  # finished: the kept row serves


@pytest.mark.parametrize(("event", "read"), [("push", 1), ("pull_request", 0)])
async def test_the_attempt_before_a_passing_rerun_on_main_is_read_once(
    event: str, read: int
) -> None:
    fixture = Rerun(event=event)
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        first = await fetch_main(api, client, "fixture", (), None)
        await fetch_main(api, client, "fixture", (), first)
    assert attempts(fixture) == read
    assert len(first.records) == 1 + read


async def test_an_attempt_github_no_longer_has_is_not_asked_for_again() -> None:
    fixture = Rerun()
    fixture.attempt, fixture.first = 1, "running"
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        held = await fetch_main(api, client, "fixture", (), None)
        fixture.attempt, fixture.gone = 2, True
        for _ in range(3):
            held = await fetch_main(api, client, "fixture", (), held)
    assert attempts(fixture) == 1
    assert [run.key for run in held.records] == ["50/2"]


async def test_a_failure_no_poll_saw_raises_a_flake_candidate(tmp_path: Path) -> None:
    fixture = Rerun(newer=True)
    clock = FixedClock()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
            await GitHubPoller(
                ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1
            ).poll(client)
            details = GitHubDetailPoller(ledger, clock, GitHubReadClient(API, REPO), credential)
            await details.poll(client)
        found = [
            event.fields["check_id"]
            for event in await store.events_after(0)
            if event.kind == FLAKE_EVENT
        ]
        assert found == [301]
    finally:
        await ledger.stop()
        await store.close()
