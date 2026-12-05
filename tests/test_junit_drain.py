"""JUnit lookups on completed attempts drain a backlog in a few polls with bounded requests."""

import logging
from dataclasses import replace
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import details as details_adapter
from plotroom.adapters.github.ci import JUNIT_UNAVAILABLE_REFRESHES, JUnitBudget, fetch_checks
from plotroom.adapters.github.details import MAX_JUNIT_WAITS, GitHubDetailPoller
from plotroom.adapters.github.junit import JUnitCache, JUnitReader
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.core.events import format_time
from plotroom.core.github import (
    HELD_JUNIT_PULL_BUDGET,
    JUNIT_RELEASED,
    JUNIT_WAIT,
    PULL_DETAIL_ATTEMPT_PREFIX,
    TERMINAL_PULL_DETAIL_BUDGET,
    FetchCursor,
    ObservedPull,
    PullRequest,
    apply_pull_poll,
)
from plotroom.core.github_projection import CHECKS, GitHubRecord, GitHubResource, apply_resource
from plotroom.core.merge_flakes import JUNIT_OPEN_STATES
from plotroom.core.unit_of_work import UnitOfWork
from test_merge_flakes import API, REPO, annotation, check
from test_merge_sha_backfill import running

EXIT = {**annotation(".github", ""), "message": "Process completed with exit code 1."}
STAMP = "2026-11-22T12:00:00Z"
# The trial's run: 46 attempts, the latest queued for days after its checks had all completed.
QUEUED_ATTEMPT = 46
QUEUED_SINCE = "2026-11-23T16:51:09Z"


class Backlog:
    """Merged heads, each with one run of many attempts and its failed checks.

    A late attempt's job list is slow in the trial (about six seconds), so lists and job reads
    are counted here: a run that holds no report must need neither. ``reads`` counts every
    request, check lists and annotations too. A run in ``queued`` is left as GitHub left the
    trial's: its latest attempt waits, and every check it holds completed before that attempt
    began. A read nothing here serves answers 404 when ``others_missing`` is set.
    """

    def __init__(
        self,
        runs: int,
        per_run: int,
        *,
        reports: frozenset[int] = frozenset(),
        sizes: dict[int, int] | None = None,
        queued: frozenset[int] = frozenset(),
        others_missing: bool = False,
    ) -> None:
        self.runs = runs
        self.per_run = per_run
        self.reports = reports  # runs (1-based) that hold a report artifact of some other job
        self.sizes = sizes or {}  # runs with a check count other than ``per_run``
        self.queued = queued
        self.others_missing = others_missing
        self.requests: list[str] = []  # Actions reads: runs, jobs, attempts and artifacts
        self.reads: list[str] = []  # every request

    def head(self, run: int) -> str:
        return f"{run:040x}"

    def ids(self, run: int) -> list[int]:
        return [run * 1000 + index for index in range(self.sizes.get(run, self.per_run))]

    def run_of(self, identifier: int) -> int:
        return identifier // 1000

    def attempt(self, run: int) -> int:
        return QUEUED_ATTEMPT if run in self.queued else 50

    def job(self, identifier: int) -> dict[str, Any]:
        run = self.run_of(identifier)
        return {
            "id": identifier,
            "name": f"job-{identifier}",
            "status": "completed",
            "conclusion": "failure",
            "check_run_url": f"{API}/repos/{REPO}/check-runs/{identifier}",
            "run_id": 500 + run,
            "run_attempt": self.attempt(run) - (run in self.queued),
            "head_sha": self.head(run),
            "started_at": STAMP,
            "completed_at": STAMP,
            "runner_id": 7,
            "steps": [],
        }

    def check_page(self, request: httpx.Request, run: int, page: int) -> httpx.Response:
        rows: list[dict[str, Any]] = []
        for identifier in self.ids(run):
            row = check(identifier, f"job-{identifier}", "failure", self.head(run), 1)
            row["app"] = {"id": 8, "slug": "github-actions"}
            row["check_suite"] = {"id": run}
            rows.append(row)
        return self.paged(request, "check_runs", rows, page)

    def paged(
        self, request: httpx.Request, key: str, rows: list[dict[str, Any]], page: int
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if len(rows) > page * 100:
            headers["Link"] = f'<{request.url.copy_merge_params({"page": page + 1})}>; rel="next"'
        listed = rows[(page - 1) * 100 : page * 100]
        return httpx.Response(200, json={key: listed, "total_count": len(rows)}, headers=headers)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        self.reads.append(path)
        if path.startswith("/commits/") and path.endswith("/check-runs"):
            run, page = int(path.split("/")[2], 16), int(request.url.params["page"])
            return self.check_page(request, run, page)
        if path.endswith("/annotations"):
            return httpx.Response(200, json=[EXIT])
        if path == "/actions/runs" and "check_suite_id" in request.url.params:
            self.requests.append(path)
            run = int(request.url.params["check_suite_id"])
            identity = {"id": 70, "full_name": REPO}
            row = {
                "id": 500 + run,
                "check_suite_id": run,
                "head_sha": self.head(run),
                "repository": identity,
                "head_repository": identity,
                "run_attempt": self.attempt(run),
                "status": "queued" if run in self.queued else "completed",
            }
            if run in self.queued:
                row["run_started_at"] = QUEUED_SINCE
            return httpx.Response(200, json={"workflow_runs": [row], "total_count": 1})
        if path.startswith("/actions/jobs/"):
            self.requests.append(path)
            return httpx.Response(200, json=self.job(int(path.rsplit("/", 1)[1])))
        if "/attempts/" in path:
            self.requests.append(path)
            run, page = int(path.split("/")[3]) - 500, int(request.url.params["page"])
            jobs = [self.job(identifier) for identifier in self.ids(run)]
            return self.paged(request, "jobs", jobs, page)
        if path.startswith("/actions/runs/") and path.endswith("/artifacts"):
            self.requests.append(path)
            run = int(path.split("/")[3])
            name = f"plotroom-junit-{run}-9-" + "0" * 64
            artifacts = [{"name": name}] if run - 500 in self.reports else []
            return httpx.Response(200, json={"artifacts": artifacts, "total_count": len(artifacts)})
        if self.others_missing:
            return httpx.Response(404, json={"message": "Not Found"})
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
        "/actions/jobs/1000"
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
        f"/actions/jobs/{1000 + index}" for index in range(3)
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


# The trial (#414): 65 merged PRs held for 549 open lookups. The first head's run is the one
# GitHub left queued after 46 attempts, with 183 checks; the others completed with no report.
HELD = 65
QUEUED_RUN = 1
TRIAL_SIZES = {QUEUED_RUN: 183, **dict.fromkeys(range(48, HELD + 1), 5)}


def junit_read(path: str) -> bool:
    """A read of the checks or of their JUnit: check lists, annotations and Actions reads."""
    return path.startswith(("/commits/", "/check-runs/", "/actions/"))


async def test_held_merged_prs_drain_their_open_reads_in_a_bounded_number_of_polls(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backlog = Backlog(
        runs=HELD,
        per_run=6,
        sizes=TRIAL_SIZES,
        queued=frozenset({QUEUED_RUN}),
        others_missing=True,
    )
    assert sum(len(backlog.ids(run)) for run in range(1, HELD + 1)) == 549
    clock = FixedClock(datetime(2026, 11, 25, 12, tzinfo=UTC))  # days after the queued start
    api = GitHubReadClient(API, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    transport = httpx.MockTransport(backlog.handle)
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=transport) as client,
    ):
        seeded_at = format_time(clock.now())
        pulls = tuple(
            ObservedPull(
                run,
                f"worker-{run}",
                backlog.head(run),
                REPO,
                "merged",
                STAMP,
                "",
                merge_commit_sha="f" * 40,
                merged_at=STAMP,
            )
            for run in range(1, HELD + 1)
        )
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, pulls, seeded_at))
        for run in range(1, HELD + 1):
            # Each head was read before, its lookups left for later: the held reads start there.
            seeded = await fetch_checks(
                api, client, "fixture", backlog.head(run), allow_junit_lookup=False
            )

            async def seed(
                uow: UnitOfWork, run: int = run, seeded: GitHubResource = seeded
            ) -> None:
                await apply_resource(uow, REPO, CHECKS, backlog.head(run), seeded, seeded_at)
                await uow.save_fetch_cursor(
                    REPO,
                    f"{PULL_DETAIL_ATTEMPT_PREFIX}{run}",
                    FetchCursor(f"{JUNIT_WAIT}8", seeded_at, 1),
                )

            await ledger.run("system", seed)
        backlog.requests.clear()
        poller = GitHubDetailPoller(ledger, clock, api, credential)
        lookups = JUnitBudget().attempts_left
        per_poll: list[int] = []
        actions_per_poll: list[int] = []
        for poll in range(1, 3 * ceil(HELD / lookups)):
            clock.advance(300)
            backlog.reads.clear()
            backlog.requests.clear()
            await poller.poll(client)
            per_poll.append(sum(junit_read(path) for path in backlog.reads))
            actions_per_poll.append(len(backlog.requests))
            states: set[str] = set()
            for run in range(1, HELD + 1):
                stored = await ledger.github_resource(REPO, CHECKS, backlog.head(run))
                assert stored is not None
                states |= {row.details["junit_state"] for row in stored.records}
            marks = [
                await ledger.fetch_cursor(REPO, f"{PULL_DETAIL_ATTEMPT_PREFIX}{run}")
                for run in range(1, HELD + 1)
            ]
            waits = [
                int(mark.watermark.removeprefix(JUNIT_WAIT))
                for mark in marks
                if mark is not None and mark.watermark.startswith(JUNIT_WAIT)
            ]
            assert all(used < MAX_JUNIT_WAITS for used in waits)
            if poll == 1:
                # Eight lookups visit eight heads, the queued run's among them, and release them.
                # The rest were not visited: no pass spent, their place in line kept.
                assert waits == [8] * (HELD - lookups)
                assert sum(mark is not None and mark.as_of == seeded_at for mark in marks) == (
                    HELD - lookups
                )
                queued = await ledger.github_resource(REPO, CHECKS, backlog.head(QUEUED_RUN))
                assert queued is not None
                assert {row.details["junit_state"] for row in queued.records} == {"no_report"}
            if states == {"no_report"}:
                break
        else:
            pytest.fail(f"not drained: {per_poll}")
    assert poll <= ceil(HELD / lookups)  # one lookup a head: 9 polls
    # Each visit reads its head's check list (two pages for the queued run's 183 checks), and the
    # terminal slots read theirs; each lookup here is a run read and one artifact listing.
    pages = ceil(max(TRIAL_SIZES.values()) / 100)
    assert max(per_poll) <= (HELD_JUNIT_PULL_BUDGET + TERMINAL_PULL_DETAIL_BUDGET) * pages + 2 * (
        lookups
    )
    assert max(actions_per_poll) <= 2 * lookups
    assert not [path for path in backlog.reads if "/jobs" in path]  # no job or list read
    assert not [r for r in caplog.records if "left the poll" in r.getMessage()]


async def test_a_held_head_an_open_pr_read_this_poll_is_not_read_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    # PR 1 is open on head 1, and PR 2, merged and held, shares it. PR 3 is held on head 2.
    backlog = Backlog(runs=2, per_run=3, others_missing=True)
    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client,
    ):
        seeded_at = format_time(clock.now())
        states: tuple[tuple[int, int, Literal["open", "merged"]], ...] = (
            (1, 1, "open"),
            (2, 1, "merged"),
            (3, 2, "merged"),
        )
        pulls = tuple(
            ObservedPull(number, f"worker-{number}", backlog.head(run), REPO, state, STAMP, "")
            for number, run, state in states
        )
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, pulls, seeded_at))
        for run, number in ((1, 2), (2, 3)):
            seeded = await fetch_checks(
                api, client, "fixture", backlog.head(run), allow_junit_lookup=False
            )

            async def seed(
                uow: UnitOfWork,
                run: int = run,
                number: int = number,
                seeded: GitHubResource = seeded,
            ) -> None:
                await apply_resource(uow, REPO, CHECKS, backlog.head(run), seeded, seeded_at)
                await uow.save_fetch_cursor(
                    REPO,
                    f"{PULL_DETAIL_ATTEMPT_PREFIX}{number}",
                    FetchCursor(f"{JUNIT_WAIT}8", seeded_at, 1),
                )

            await ledger.run("system", seed)
        backlog.reads.clear()
        clock.advance(300)
        await GitHubDetailPoller(ledger, clock, api, credential).poll(client)
        # The open PR's read of head 1 answered for PR 2, which was released with it.
        assert backlog.reads.count(f"/commits/{backlog.head(1)}/check-runs") == 1
        assert backlog.reads.count(f"/commits/{backlog.head(2)}/check-runs") == 1
        for number in (2, 3):
            mark = await ledger.fetch_cursor(REPO, f"{PULL_DETAIL_ATTEMPT_PREFIX}{number}")
            assert mark is not None
            assert (mark.watermark, mark.generation) == (JUNIT_RELEASED, 2)
    said = [m for m in caplog.messages if m.startswith("Held merged PRs this poll")]
    assert said == [
        "Held merged PRs this poll: 2 selected, 1 heads read, 1 on heads already read, "
        "0 left for a later poll; their JUnit lookups: 0 cut off, 0 deferred"
    ]


@pytest.mark.parametrize("cooled_first", [True, False])
async def test_checks_in_a_cooldown_take_their_runs_whole_answer(cooled_first: bool) -> None:
    # The trial's 90/3 shape, small: one head, one completed run with no report. Three checks sit
    # out the cooldown of an old failed lookup; the poll's one lookup for the others learns that
    # the run holds no report, which answers for the three too, at no request of theirs.
    backlog = Backlog(runs=1, per_run=8)
    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client:
        head = backlog.head(1)
        seeded = await fetch_checks(api, client, "fixture", head, allow_junit_lookup=False)
        records: list[GitHubRecord] = []
        for index, record in enumerate(seeded.records):
            details = dict(record.details)
            if index < 3:
                details.update(
                    junit_state="unavailable",
                    junit_unavailable_remaining=JUNIT_UNAVAILABLE_REFRESHES,
                    junit_failure="TimeoutError, at junit.py:1",
                )
            elif cooled_first:
                # A cooldown that has run out: the same visit tier, so the cooled are visited first.
                details["junit_state"] = "unavailable"
                details.pop("junit_deferred_polls", None)
            records.append(replace(record, details=details))
        backlog.requests.clear()
        result = await fetch_checks(
            api, client, "fixture", head, replace(seeded, records=tuple(records))
        )
    for record in result.records:
        assert record.details["junit_state"] == "no_report"
        assert "junit_failure" not in record.details
        assert "junit_unavailable_remaining" not in record.details
    assert backlog.requests == ["/actions/runs", "/actions/runs/501/artifacts"]


async def test_a_held_head_of_many_foreign_suites_converges_without_cooldowns() -> None:
    # Ten checks, each in a run from a fork: none can have a report. More suites than the held
    # budget's lookups must still settle, so an ineligible check keeps its cooldown.
    head = "a" * 40
    lookups: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path.endswith("/check-runs"):
            rows: list[dict[str, Any]] = []
            for suite in range(1, 11):
                row = check(suite, f"job-{suite}", "failure", head, 1)
                row["app"] = {"id": 8, "slug": "github-actions"}
                row["check_suite"] = {"id": suite}
                rows.append(row)
            return httpx.Response(200, json={"check_runs": rows, "total_count": len(rows)})
        if path.endswith("/annotations"):
            return httpx.Response(200, json=[EXIT])
        assert path == "/actions/runs"
        suite = int(request.url.params["check_suite_id"])
        lookups.append(f"suite/{suite}")
        run = {
            "id": 500 + suite,
            "check_suite_id": suite,
            "head_sha": head,
            "repository": {"id": 70, "full_name": REPO},
            "head_repository": {"id": 71, "full_name": "contributor/fork"},
            "run_attempt": 1,
            "status": "completed",
        }
        return httpx.Response(200, json={"workflow_runs": [run], "total_count": 1})

    api = GitHubReadClient(API, REPO)
    observed: GitHubResource | None = None
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for _ in range(3):
            lookups.clear()
            observed = await fetch_checks(
                api, client, "fixture", head, observed, junit_cooldowns=False
            )
    assert observed is not None
    assert not [
        row for row in observed.records if row.details.get("junit_state") in JUNIT_OPEN_STATES
    ]
    assert not lookups  # settled: the third poll reads nothing


async def poll_merged(
    tmp_path: Path,
    backlog: Backlog,
    held: dict[int, str],
    budgets: list[JUnitBudget],
    monkeypatch: pytest.MonkeyPatch,
    *,
    open_pulls: tuple[int, ...] = (),
) -> dict[int, str]:
    """One detail poll of merged PRs on head 1, with the given marks; return the marks after.
    ``open_pulls`` are open PRs on that head too.

    ``budgets`` are the JUnit budgets the poll makes, in order: the main loop's, then the held
    pass's. A PR's other details (threads, files, labels) read complete.
    """
    for name in ("fetch_threads", "fetch_files", "fetch_labels"):
        monkeypatch.setattr(details_adapter, name, _complete_details)
    supply = iter(budgets)
    monkeypatch.setattr(details_adapter, "JUnitBudget", lambda: next(supply))
    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client,
    ):
        seeded_at = format_time(clock.now())
        states: dict[int, Literal["open", "merged"]] = {
            **dict.fromkeys(held, "merged"),
            **dict.fromkeys(open_pulls, "open"),
        }
        pulls = tuple(
            ObservedPull(number, f"worker-{number}", backlog.head(1), REPO, state, STAMP, "")
            for number, state in states.items()
        )
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, pulls, seeded_at))

        async def seed(uow: UnitOfWork) -> None:
            for number, mark in held.items():
                if mark:
                    await uow.save_fetch_cursor(
                        REPO,
                        f"{PULL_DETAIL_ATTEMPT_PREFIX}{number}",
                        FetchCursor(mark, seeded_at, 1),
                    )

        await ledger.run("system", seed)
        clock.advance(300)
        await GitHubDetailPoller(ledger, clock, api, credential).poll(client)
        marks: dict[int, str] = {}
        for number in held:
            cursor = await ledger.fetch_cursor(REPO, f"{PULL_DETAIL_ATTEMPT_PREFIX}{number}")
            marks[number] = cursor.watermark if cursor is not None else ""
        return marks


async def _complete_details(*args: object) -> GitHubResource:
    pull = args[-1]
    assert isinstance(pull, PullRequest)
    return GitHubResource((), attributes={"head_sha": pull.head_sha, "pull_version": pull.version})


async def test_a_new_merge_held_by_its_full_read_spends_one_pass_a_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Its first full read, in a terminal slot, leaves its lookups waiting and holds it. The held
    # pass of the same poll does not record it again.
    backlog = Backlog(runs=1, per_run=3, others_missing=True)
    budgets = [JUnitBudget(attempts_left=0), JUnitBudget(attempts_left=0)]
    marks = await poll_merged(tmp_path, backlog, {1: ""}, budgets, monkeypatch)
    assert marks == {1: f"{JUNIT_WAIT}1"}


async def test_a_held_head_read_only_for_a_merged_pr_gets_its_own_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PR 1, a new merge, takes a terminal slot; the main loop's budget leaves its head's lookups
    # waiting. PR 2, held on the same head, is not charged a pass from that read: it gets its own
    # visit on the held budget, which settles the run.
    backlog = Backlog(runs=1, per_run=3, others_missing=True)
    budgets = [JUnitBudget(attempts_left=0), JUnitBudget()]
    marks = await poll_merged(tmp_path, backlog, {1: "", 2: f"{JUNIT_WAIT}8"}, budgets, monkeypatch)
    assert marks[2] == JUNIT_RELEASED
    assert backlog.reads.count(f"/commits/{backlog.head(1)}/check-runs") == 2


async def test_an_open_prs_read_with_no_lookup_turn_spends_no_held_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PR 1 is open on the head PR 2 is held on, and the main loop's budget leaves the head's
    # lookups waiting. That read gave PR 2 no turn: its mark stands, and the head is not read
    # twice, which would unbind the open PR's commit statuses from its checks.
    backlog = Backlog(runs=1, per_run=3, others_missing=True)
    budgets = [JUnitBudget(attempts_left=0), JUnitBudget()]
    marks = await poll_merged(
        tmp_path, backlog, {2: f"{JUNIT_WAIT}8"}, budgets, monkeypatch, open_pulls=(1,)
    )
    assert marks[2] == f"{JUNIT_WAIT}8"
    assert backlog.reads.count(f"/commits/{backlog.head(1)}/check-runs") == 1


async def test_a_held_pass_starts_no_head_once_its_requests_are_spent(tmp_path: Path) -> None:
    # Three held heads whose stored rows a failed read left incomplete: each visit reads one
    # annotation per check again. The pass stops starting heads after MAX_HELD_REQUESTS, and a
    # head it does not start keeps its mark and its place.
    backlog = Backlog(runs=3, per_run=60, others_missing=True)
    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client,
    ):
        seeded_at = format_time(clock.now())
        pulls = tuple(
            ObservedPull(run, f"worker-{run}", backlog.head(run), REPO, "merged", STAMP, "")
            for run in (1, 2, 3)
        )
        await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, None, pulls, seeded_at))
        for run in (1, 2, 3):
            seeded = await fetch_checks(
                api, client, "fixture", backlog.head(run), allow_junit_lookup=False
            )

            async def seed(
                uow: UnitOfWork, run: int = run, seeded: GitHubResource = seeded
            ) -> None:
                incomplete = replace(seeded, complete=False)
                await apply_resource(uow, REPO, CHECKS, backlog.head(run), incomplete, seeded_at)
                await uow.save_fetch_cursor(
                    REPO,
                    f"{PULL_DETAIL_ATTEMPT_PREFIX}{run}",
                    FetchCursor(f"{JUNIT_WAIT}8", seeded_at, 1),
                )

            await ledger.run("system", seed)
        backlog.reads.clear()
        clock.advance(300)
        await GitHubDetailPoller(ledger, clock, api, credential).poll(client)
        annotations = [path for path in backlog.reads if path.endswith("/annotations")]
        assert len(annotations) == 120  # two heads; the third was not started
        assert f"/commits/{backlog.head(3)}/check-runs" not in backlog.reads
        mark = await ledger.fetch_cursor(REPO, f"{PULL_DETAIL_ATTEMPT_PREFIX}3")
        assert mark is not None
        assert (mark.watermark, mark.as_of) == (f"{JUNIT_WAIT}8", seeded_at)
