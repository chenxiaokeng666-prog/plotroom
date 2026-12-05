"""JUnit lookups on completed attempts drain a backlog in a few polls with bounded requests."""

import logging
from typing import Any

import httpx
import pytest

from plotroom.adapters.github.ci import JUnitBudget, fetch_checks
from plotroom.adapters.github.junit import JUnitCache, JUnitReader
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.core.github_projection import GitHubResource
from test_merge_flakes import API, REPO, annotation, check

EXIT = {**annotation(".github", ""), "message": "Process completed with exit code 1."}
STAMP = "2026-11-22T12:00:00Z"


class Backlog:
    """Merged heads, each with one completed run of many attempts and its failed checks.

    A late attempt's job list is slow in the trial (about six seconds), so lists and job reads
    are counted here: a run that holds no report must need neither.
    """

    def __init__(self, runs: int, per_run: int, *, reports: frozenset[int] = frozenset()) -> None:
        self.runs = runs
        self.per_run = per_run
        self.reports = reports  # runs (1-based) that hold a report artifact of some other job
        self.requests: list[str] = []

    def head(self, run: int) -> str:
        return f"{run:040x}"

    def ids(self, run: int) -> list[int]:
        return [1000 + run * 100 + index for index in range(self.per_run)]

    def run_of(self, identifier: int) -> int:
        return (identifier - 1000) // 100

    def job(self, identifier: int) -> dict[str, Any]:
        run = self.run_of(identifier)
        return {
            "id": identifier,
            "name": f"job-{identifier}",
            "status": "completed",
            "conclusion": "failure",
            "check_run_url": f"{API}/repos/{REPO}/check-runs/{identifier}",
            "run_id": 500 + run,
            "run_attempt": 50,
            "head_sha": self.head(run),
            "started_at": STAMP,
            "completed_at": STAMP,
            "runner_id": 7,
            "steps": [],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path.startswith("/commits/") and path.endswith("/check-runs"):
            run = int(path.split("/")[2], 16)
            rows: list[dict[str, Any]] = []
            for identifier in self.ids(run):
                row = check(identifier, f"job-{identifier}", "failure", self.head(run), 1)
                row["app"] = {"id": 8, "slug": "github-actions"}
                row["check_suite"] = {"id": run}
                rows.append(row)
            return httpx.Response(200, json={"check_runs": rows, "total_count": len(rows)})
        if path.endswith("/annotations"):
            return httpx.Response(200, json=[EXIT])
        self.requests.append(path)
        if path == "/actions/runs":
            run = int(request.url.params["check_suite_id"])
            identity = {"id": 70, "full_name": REPO}
            row = {
                "id": 500 + run,
                "check_suite_id": run,
                "head_sha": self.head(run),
                "repository": identity,
                "head_repository": identity,
                "run_attempt": 50,
                "status": "completed",
            }
            return httpx.Response(200, json={"workflow_runs": [row], "total_count": 1})
        if path.startswith("/actions/jobs/"):
            return httpx.Response(200, json=self.job(int(path.rsplit("/", 1)[1])))
        if "/attempts/" in path:
            run = int(path.split("/")[3]) - 500
            jobs = [self.job(identifier) for identifier in self.ids(run)]
            return httpx.Response(200, json={"jobs": jobs, "total_count": len(jobs)})
        if path.endswith("/artifacts"):
            run = int(path.split("/")[3])
            name = f"plotroom-junit-{run}-9-" + "0" * 64
            artifacts = [{"name": name}] if run - 500 in self.reports else []
            return httpx.Response(200, json={"artifacts": artifacts, "total_count": len(artifacts)})
        raise AssertionError(path)


async def polls_until_final(
    backlog: Backlog, cache: JUnitCache, *, limit: int = 40
) -> tuple[int, list[int]]:
    """Poll every head with one budget a poll, as the detail poller does, until no check
    waits; return the polls taken and each poll's JUnit requests."""
    api = GitHubReadClient(API, REPO)
    observed: dict[int, GitHubResource] = {}
    per_poll: list[int] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client:
        for poll in range(1, limit + 1):
            before = len(backlog.requests)
            budget = JUnitBudget()
            for run in range(1, backlog.runs + 1):
                observed[run] = await fetch_checks(
                    api,
                    client,
                    "fixture",
                    backlog.head(run),
                    observed.get(run),
                    junit_budget=budget,
                    junit_cache=cache,
                )
            per_poll.append(len(backlog.requests) - before)
            states = {
                row.details.get("junit_state")
                for result in observed.values()
                for row in result.records
            }
            if states <= {"no_report"}:
                return poll, per_poll
    raise AssertionError(f"not drained in {limit} polls: {per_poll}")


async def test_a_backlog_on_runs_without_reports_drains_in_one_read_per_run() -> None:
    # 31 runs as in the trial, eight lookups a poll: each run's first check reads the run and
    # its artifacts, and that answers for every check of the run.
    backlog = Backlog(runs=31, per_run=19)
    polls, per_poll = await polls_until_final(backlog, JUnitCache())
    assert polls == 4  # ceil(31 runs / 8 lookups a poll)
    assert max(per_poll) <= 2 * JUnitBudget().attempts_left  # bounded: two reads per run
    assert not [path for path in backlog.requests if "/jobs" in path]  # no job or list read


async def test_a_run_with_reports_reads_each_failed_job_and_its_attempt_list_once() -> None:
    backlog = Backlog(runs=2, per_run=5, reports=frozenset({1}))
    polls, _ = await polls_until_final(backlog, JUnitCache())
    assert polls == 1
    # Run 501 holds a report: its first failed job is read and its attempt listed, and the list
    # attributes the other four with no read of their own. Run 502 holds none and needs neither.
    assert [path for path in backlog.requests if path.startswith("/actions/jobs/")] == [
        "/actions/jobs/1100"
    ]
    assert backlog.requests.count("/actions/runs/501/attempts/50/jobs") == 1
    assert not [path for path in backlog.requests if "/502/attempts/" in path]


async def test_a_finished_attempts_list_and_a_completed_job_are_read_once_across_polls() -> None:
    backlog = Backlog(runs=1, per_run=3, reports=frozenset({1}))
    cache = JUnitCache()
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client:
        head = backlog.head(1)
        listed = await fetch_checks(api, client, "fixture", head, allow_junit_lookup=False)
        checks = [record.fields for record in listed.records]
        for fields in checks:  # one reader a poll, as the detail poller makes them
            reader = JUnitReader(api, client, "fixture", cache)
            assert await reader.evidence(fields, 1, passed=False) == "no_report"
        reader = JUnitReader(api, client, "fixture", cache)
        assert await reader.evidence(checks[0], 1, passed=False) == "no_report"
    assert backlog.requests.count("/actions/runs/501/attempts/50/jobs") == 1
    assert [path for path in backlog.requests if path.startswith("/actions/jobs/")] == [
        f"/actions/jobs/{1100 + index}" for index in range(3)
    ]


async def test_a_poll_says_once_how_many_lookups_the_budget_cut_or_left(
    caplog: pytest.LogCaptureFixture,
) -> None:
    budget = JUnitBudget(attempts_left=2)
    backlog = Backlog(runs=5, per_run=2)
    api = GitHubReadClient(API, REPO)
    cache = JUnitCache()
    states: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client:
        for run in range(1, 6):
            result = await fetch_checks(
                api, client, "fixture", backlog.head(run), junit_budget=budget, junit_cache=cache
            )
            states += [row.details["junit_state"] for row in result.records]
    # Two runs read: their four checks are final. The other three runs' first lookups were
    # refused at their first request, and so were their second checks'.
    assert states.count("no_report") == 4
    assert states.count("deferred") == 6
    assert (budget.cut_off, budget.deferred) == (0, 6)
    # Nothing is said per check: the detail poll says the counts once (test_github_junit).
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
