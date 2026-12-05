"""JUnit lookups drain a backlog in a few polls with bounded requests, unread heads' too."""

import json
import logging
import sqlite3
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from math import ceil
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from fakes import FixedClock, MemoryStore
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import details as details_adapter
from plotroom.adapters.github.ci import JUNIT_UNAVAILABLE_REFRESHES, JUnitBudget, fetch_checks
from plotroom.adapters.github.details import MAX_HELD_REQUESTS, MAX_JUNIT_WAITS, GitHubDetailPoller
from plotroom.adapters.github.junit import JUnitCache, JUnitReader
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.adapters.store_sqlite.github_sql import UNREAD_JUNIT_HEADS
from plotroom.adapters.store_sqlite.migrate import alembic_config, upgrade_to_head
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import (
    HELD_JUNIT_PULL_BUDGET,
    JUNIT_RELEASED,
    JUNIT_WAIT,
    JUNIT_WAIT_ENDED,
    PULL_DETAIL_ATTEMPT_PREFIX,
    PULL_REQUESTS,
    REVIEW_WAIT,
    TERMINAL_PULL_DETAIL_BUDGET,
    UNREAD_HEAD_NEXT,
    UNREAD_HEAD_PREFIX,
    UNREAD_JUNIT_HEAD_BUDGET,
    FetchCursor,
    ObservedPull,
    PullRequest,
    apply_pull_poll,
)
from plotroom.core.github_projection import (
    CHECKS,
    MAIN,
    GitHubRecord,
    GitHubResource,
    apply_resource,
)
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import JUNIT_OPEN_STATES
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.ports.store import Store
from test_merge_flakes import API, REPO, annotation, check
from test_merge_sha_backfill import running
from test_migrations import _migrations_at  # pyright: ignore[reportPrivateUsage]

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


# The unread sweep (#419): heads no pull request reads again that still have open lookups.
MAIN_HEAD = "f" * 40
UNREAD_CAUSE = "not read again: no pull request reads this head any longer"
# The trial: 141 open checks on 21 heads no pull request points at, 20 on 5 closed PRs.
ORPHANS = 21
CLOSED = 5
UNREAD_SIZES = {
    **{run: 7 if run <= 15 else 6 for run in range(1, ORPHANS + 1)},
    **dict.fromkeys(range(ORPHANS + 1, ORPHANS + CLOSED + 1), 4),
}


class Unread(Backlog):
    """A backlog whose default branch can be read, with faults a test turns on.

    ``main`` names the heads of the default branch's runs, newest first; ``workflow`` those of
    the configured workflow's successful runs. A run of ``main`` is completed unless in
    ``unfinished``. The tip is
    ``MAIN_HEAD``, which has no checks. A path ending in a ``broken`` suffix answers that
    status. A run in ``running`` is still in progress. A run in ``split`` gives each of its
    checks a suite, and so a run lookup, of its own; the checks of a run in ``passed``
    succeeded.
    """

    def __init__(
        self,
        runs: int,
        per_run: int,
        *,
        sizes: dict[int, int] | None = None,
        main: tuple[int, ...] = (),
        workflow: tuple[int, ...] = (),
        unfinished: frozenset[int] = frozenset(),
        split: frozenset[int] = frozenset(),
        passed: frozenset[int] = frozenset(),
    ) -> None:
        super().__init__(runs, per_run, sizes=sizes, others_missing=True)
        self.main = main
        self.workflow = workflow
        self.unfinished = unfinished
        self.split = split
        self.passed = passed
        self.broken: dict[str, int] = {}
        self.running: set[int] = set()

    def run_row(self, suite: int, run: int, status: str) -> dict[str, Any]:
        identity = {"id": 70, "full_name": REPO}
        return {
            "id": 500 + suite,
            "check_suite_id": suite,
            "head_sha": self.head(run),
            "repository": identity,
            "head_repository": identity,
            "run_attempt": self.attempt(run),
            "status": status,
        }

    def main_run(self, run: int, index: int) -> dict[str, Any]:
        unfinished = run in self.unfinished
        return {
            "id": 500 + run,
            "name": "ci",
            "status": "in_progress" if unfinished else "completed",
            "conclusion": None if unfinished else "failure",
            "head_sha": self.head(run),
            "head_branch": "trunk",
            "event": "push",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "workflow_id": 9,
            "run_attempt": 1,
            "created_at": f"2026-11-22T11:{59 - index:02d}:00Z",
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        for suffix, status in self.broken.items():
            if path.endswith(suffix):
                self.reads.append(path)
                headers = {"Retry-After": "5"} if status == 429 else {}
                return httpx.Response(status, json={"message": "fixture"}, headers=headers)
        suite = int(request.url.params.get("check_suite_id", 0))
        served: object = None
        if path == "":
            served = {"default_branch": "trunk"}
        elif path == "/branches/trunk":
            served = {"commit": {"sha": MAIN_HEAD}}
        elif path == "/actions/runs" and "branch" in request.url.params:
            listed = [self.main_run(run, index) for index, run in enumerate(self.main)]
            served = {"workflow_runs": listed, "total_count": len(listed)}
        elif path == "/actions/workflows/ci.yml/runs":
            listed = [
                {**self.main_run(run, index), "conclusion": "success"}
                for index, run in enumerate(self.workflow)
            ]
            served = {"workflow_runs": listed, "total_count": len(listed)}
        elif path == f"/commits/{MAIN_HEAD}/check-runs":
            served = {"check_runs": [], "total_count": 0}
        elif suite and (suite >= 1000 or suite in self.running):
            run = self.run_of(suite) if suite >= 1000 else suite
            row = self.run_row(suite, run, "in_progress" if run in self.running else "completed")
            if run in self.running:
                row["run_started_at"] = "2026-11-22T11:00:00Z"  # before its checks completed
            served = {"workflow_runs": [row], "total_count": 1}
        if served is not None:
            # The default branch's run list shares its path with a check suite's run read.
            self.reads.append(f"main:{path}" if "branch" in request.url.params else path)
            return httpx.Response(200, json=served)
        return super().handle(request)

    def check_page(self, request: httpx.Request, run: int, page: int) -> httpx.Response:
        response = super().check_page(request, run, page)
        data = response.json()
        for row in data["check_runs"]:
            if run in self.split:
                row["check_suite"] = {"id": row["id"]}
            if run in self.passed:
                row["conclusion"] = "success"
        return httpx.Response(200, json=data, headers=response.headers)


def sweep_reads(backlog: Backlog) -> list[str]:
    """The reads of checks and their JUnit, the main tip's empty check list aside."""
    return [p for p in backlog.reads if junit_read(p) and MAIN_HEAD not in p]


def heads_read(backlog: Backlog) -> list[int]:
    listed = [p.split("/")[2] for p in backlog.reads if p.endswith("/check-runs")]
    return [int(sha, 16) for sha in dict.fromkeys(listed) if sha != MAIN_HEAD]


@asynccontextmanager
async def sweeping(
    tmp_path: Path,
    backlog: Backlog,
    clock: FixedClock | None = None,
    *,
    ci_workflow: str | None = None,
    handler: Any = None,
) -> AsyncGenerator[tuple[Ledger, GitHubDetailPoller, httpx.AsyncClient, FixedClock]]:
    clock = clock or FixedClock(datetime(2026, 11, 22, 13, tzinfo=UTC))
    api = GitHubReadClient(API, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    transport = httpx.MockTransport(handler or backlog.handle)
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=transport) as client,
    ):
        poller = GitHubDetailPoller(ledger, clock, api, credential, ci_workflow=ci_workflow)
        yield ledger, poller, client, clock


async def seed_heads(ledger: Ledger, backlog: Backlog, runs: Iterable[int]) -> None:
    """Store each head's checks as an earlier read left them, every lookup waiting."""
    api = GitHubReadClient(API, REPO)
    at = "2026-11-22T12:00:00.000000Z"
    async with httpx.AsyncClient(transport=httpx.MockTransport(backlog.handle)) as client:
        for run in runs:
            head = backlog.head(run)
            seeded = await fetch_checks(
                api,
                client,
                "fixture",
                head,
                allow_junit_lookup=False,
                recovery_check_ids=backlog.ids(run),
            )
            await ledger.run(
                "system",
                partial(
                    apply_resource,
                    repository=REPO,
                    resource=CHECKS,
                    scope=head,
                    result=seeded,
                    as_of=at,
                ),
            )
    backlog.reads.clear()
    backlog.requests.clear()


async def track(
    ledger: Ledger,
    backlog: Backlog,
    pulls: dict[int, tuple[int, Literal["open", "closed", "merged"]]],
    marks: dict[int, str | None] | None = None,
) -> None:
    """Track PRs, ``{number: (run of its head, state)}``. A closed or merged PR is marked done
    unless ``marks`` says otherwise (None: no mark)."""
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    observed = tuple(
        ObservedPull(
            number,
            f"worker-{number}",
            backlog.head(run),
            REPO,
            state,
            STAMP,
            "",
            merge_commit_sha="e" * 40 if state == "merged" else None,
        )
        for number, (run, state) in pulls.items()
    )
    at = "2026-11-22T12:00:00.000000Z"
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, observed, at))
    for number, (_, state) in pulls.items():
        pull = await ledger.pull_request(REPO, number)
        assert pull is not None
        mark = f"{pull.updated_at}:{pull.version}" if state != "open" else None
        if marks is not None and number in marks:
            mark = marks[number]
        if mark is None:
            continue
        saved = FetchCursor(mark, at, 1)
        scope = f"{PULL_DETAIL_ATTEMPT_PREFIX}{number}"
        await ledger.run(
            "system",
            lambda uow, scope=scope, saved=saved: uow.save_fetch_cursor(REPO, scope, saved),
        )


async def head_details(ledger: Ledger, backlog: Backlog, run: int) -> list[dict[str, Any]]:
    stored = await ledger.github_resource(REPO, CHECKS, backlog.head(run))
    assert stored is not None
    return [row.details for row in stored.records]


async def open_count(ledger: Ledger, backlog: Backlog, runs: Iterable[int]) -> int:
    count = 0
    for run in runs:
        details = await head_details(ledger, backlog, run)
        count += sum(row.get("junit_state") in JUNIT_OPEN_STATES for row in details)
    return count


async def attempts(ledger: Ledger, backlog: Backlog, run: int) -> int | None:
    cursor = await ledger.fetch_cursor(REPO, f"{UNREAD_HEAD_PREFIX}{backlog.head(run)}")
    return cursor.generation - 1 if cursor is not None else None


async def next_poll(
    poller: GitHubDetailPoller, client: httpx.AsyncClient, clock: FixedClock, backlog: Backlog
) -> None:
    clock.advance(300)
    backlog.reads.clear()
    backlog.requests.clear()
    await poller.poll(client)


def assert_closed(details: list[dict[str, Any]]) -> None:
    assert details
    for row in details:
        assert row["junit_state"] == "unreadable"
        assert row["junit_failure"] == UNREAD_CAUSE
        assert "junit_final" not in row
        assert not [key for key in row if key.endswith(("_remaining", "_deferred_polls"))]


async def test_the_trials_unread_heads_end_in_a_bounded_number_of_polls(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    heads = range(1, ORPHANS + CLOSED + 1)
    backlog = Unread(len(heads), 0, sizes=UNREAD_SIZES)
    assert sum(len(backlog.ids(run)) for run in range(1, ORPHANS + 1)) == 141
    assert sum(len(backlog.ids(run)) for run in range(ORPHANS + 1, len(heads) + 1)) == 20
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, heads)
        await track(ledger, backlog, {run: (run, "closed") for run in range(ORPHANS + 1, 27)})
        assert await open_count(ledger, backlog, heads) == 161
        added: list[int] = []
        totals: list[int] = []
        polls = 0
        while polls < 8 and await open_count(ledger, backlog, heads):
            polls += 1
            await next_poll(poller, client, clock, backlog)
            totals.append(len(backlog.reads))
            added.append(len(sweep_reads(backlog)))
            assert len(heads_read(backlog)) <= UNREAD_JUNIT_HEAD_BUDGET
        assert polls == ceil(len(heads) / UNREAD_JUNIT_HEAD_BUDGET) == 7
        assert await open_count(ledger, backlog, heads) == 0
        for run in heads:
            assert {row["junit_state"] for row in await head_details(ledger, backlog, run)} == {
                "no_report"
            }
        # Nothing is left: the sweep reads and says nothing more.
        caplog.clear()
        await next_poll(poller, client, clock, backlog)
        assert not sweep_reads(backlog)
        assert not [m for m in caplog.messages if m.startswith("Unread heads")]
        quiet = len(backlog.reads)
    # Every request a poll makes, the sweep's among them: four heads, each its check list, one
    # run read and one artifact listing.
    assert max(added) == 3 * UNREAD_JUNIT_HEAD_BUDGET
    assert [total - quiet for total in totals] == added
    one_head = 1 + max(UNREAD_SIZES.values()) + 2 * max(UNREAD_SIZES.values())
    assert max(added) < MAX_HELD_REQUESTS + one_head


@pytest.mark.parametrize("state", ["unavailable", "pending"])
async def test_a_check_still_open_after_a_full_read_is_closed_and_looked_up_afresh_later(
    tmp_path: Path, state: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    backlog = Unread(1, 3)
    if state == "pending":
        backlog.running = {1}
    else:
        backlog.broken = {"/artifacts": 500}
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        # A failure an earlier read saw, which the list no longer shows, still open.
        head = backlog.head(1)
        stored = await ledger.github_resource(REPO, CHECKS, head)
        assert stored is not None
        gone = {
            "fields": {**stored.records[0].fields, "id": 7},
            "details": {**stored.records[0].details, "junit_state": "unavailable"},
        }
        history = {**stored.attributes["prior_failures"], "7": gone}
        edited = replace(stored, attributes={**stored.attributes, "prior_failures": history})
        await ledger.run("system", lambda uow: uow.save_github_resource(REPO, CHECKS, head, edited))
        # A read of this head leaves its lookups open, none of them waiting.
        read = await fetch_checks(poller.api, client, "fixture", head, now=clock.now())
        assert {row.details["junit_state"] for row in read.records} == {state}
        await next_poll(poller, client, clock, backlog)
        assert [p for p in backlog.reads if p.endswith("/artifacts")]  # it was looked up once more
        assert_closed(await head_details(ledger, backlog, 1))
        closed = await ledger.github_resource(REPO, CHECKS, head)
        assert closed is not None
        assert_closed([row["details"] for row in closed.attributes["prior_failures"].values()])
        assert await attempts(ledger, backlog, 1) == 0
        assert (
            "Unread heads with open JUnit lookups this poll: 1 selected, 1 read, 1 closed "
            "(4 checks unread), 0 left for a later poll"
        ) in caplog.messages
        await next_poll(poller, client, clock, backlog)
        assert not sweep_reads(backlog)
        # A PR returns to the head: its read looks the report up again.
        backlog.broken, backlog.running = {}, set()
        await track(ledger, backlog, {1: (1, "open")})
        await next_poll(poller, client, clock, backlog)
        assert [p for p in backlog.reads if p.endswith("/artifacts")]
        for row in await head_details(ledger, backlog, 1):
            assert row["junit_state"] == "no_report"
            assert "junit_failure" not in row


@pytest.mark.parametrize("status", [404, 422, 500])
async def test_a_head_whose_check_list_cannot_be_read_gets_three_attempts(
    tmp_path: Path, status: int
) -> None:
    backlog = Unread(1, 3)
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        backlog.broken = {f"{backlog.head(1)}/check-runs": status}
        for spent in (1, 2):
            await next_poll(poller, client, clock, backlog)
            assert await attempts(ledger, backlog, 1) == spent
            assert await open_count(ledger, backlog, (1,)) == 3
        await next_poll(poller, client, clock, backlog)
        assert_closed(await head_details(ledger, backlog, 1))
        assert await attempts(ledger, backlog, 1) == 0
        await next_poll(poller, client, clock, backlog)
        assert not sweep_reads(backlog)


async def test_a_rate_limited_read_of_an_unread_head_spends_no_attempt(tmp_path: Path) -> None:
    backlog = Unread(1, 3)
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        backlog.broken = {f"{backlog.head(1)}/check-runs": 429}
        for _ in range(4):
            await next_poll(poller, client, clock, backlog)
            assert heads_read(backlog) == [1]
            assert await attempts(ledger, backlog, 1) is None
            assert await open_count(ledger, backlog, (1,)) == 3
        backlog.broken = {}
        await next_poll(poller, client, clock, backlog)
        assert await open_count(ledger, backlog, (1,)) == 0


async def test_attempts_survive_a_restart(tmp_path: Path) -> None:
    backlog = Unread(1, 3)
    clock = FixedClock(datetime(2026, 11, 22, 13, tzinfo=UTC))
    async with sweeping(tmp_path, backlog, clock) as (ledger, poller, client, _):
        await seed_heads(ledger, backlog, (1,))
        backlog.broken = {f"{backlog.head(1)}/check-runs": 500}
        for _ in range(2):
            await next_poll(poller, client, clock, backlog)
        assert await attempts(ledger, backlog, 1) == 2
    async with sweeping(tmp_path, backlog, clock) as (ledger, poller, client, _):
        await next_poll(poller, client, clock, backlog)
        assert_closed(await head_details(ledger, backlog, 1))


async def test_a_head_a_pr_returns_to_during_its_read_is_not_closed(tmp_path: Path) -> None:
    backlog = Unread(1, 3)
    backlog.broken = {"/artifacts": 500}
    opened: list[Ledger] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        if opened and request.url.path.endswith(f"{backlog.head(1)}/check-runs"):
            await track(opened.pop(), backlog, {1: (1, "open")})
        return backlog.handle(request)

    async with sweeping(tmp_path, backlog, handler=handle) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        opened.append(ledger)
        await next_poll(poller, client, clock, backlog)
        assert not opened
        details = await head_details(ledger, backlog, 1)
        assert {row["junit_state"] for row in details} == {"unavailable"}


async def test_a_head_a_pr_returns_to_between_attempts_is_left_to_that_pr(tmp_path: Path) -> None:
    backlog = Unread(1, 3)
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        backlog.broken = {f"{backlog.head(1)}/check-runs": 500}
        for _ in range(2):
            await next_poll(poller, client, clock, backlog)
        await track(ledger, backlog, {1: (1, "open")})
        for _ in range(3):
            await next_poll(poller, client, clock, backlog)
        assert await attempts(ledger, backlog, 1) == 2
        assert await open_count(ledger, backlog, (1,)) == 3


async def test_only_a_first_read_that_leaves_lookups_waiting_spends_an_attempt(
    tmp_path: Path,
) -> None:
    # Head 1 takes six of the poll's eight lookups and ends. Head 2 gets two of its six: it was
    # not the first read, so it spends nothing and comes first next poll.
    backlog = Unread(2, 6, split=frozenset({1, 2}))
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1, 2))
        await next_poll(poller, client, clock, backlog)
        assert await open_count(ledger, backlog, (1,)) == 0
        assert await open_count(ledger, backlog, (2,)) == 4
        assert await attempts(ledger, backlog, 2) == 0
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [2]
        assert await open_count(ledger, backlog, (2,)) == 0
        assert {row["junit_state"] for row in await head_details(ledger, backlog, 2)} == {
            "no_report"
        }


async def test_a_head_too_big_for_three_full_reads_is_closed(tmp_path: Path) -> None:
    # Forty runs on one head, eight lookups a poll. Head 2 is not started once the budget is
    # spent, and comes first next poll. Head 1's three attempts are its three first reads (24
    # runs) and the one read between, second in line, adds seven and spends nothing.
    backlog = Unread(2, 3, sizes={1: 40}, split=frozenset({1}))
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1, 2))
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [1]
        assert (await attempts(ledger, backlog, 1), await attempts(ledger, backlog, 2)) == (1, None)
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [2, 1]
        assert await open_count(ledger, backlog, (2,)) == 0
        assert await attempts(ledger, backlog, 1) == 1  # second in line: nothing spent
        for spent in (2, 0):
            await next_poll(poller, client, clock, backlog)
            assert heads_read(backlog) == [1]
            assert await attempts(ledger, backlog, 1) == spent
        states = [row["junit_state"] for row in await head_details(ledger, backlog, 1)]
        assert (states.count("no_report"), states.count("unreadable")) == (31, 9)


async def test_the_sweep_starts_no_head_once_its_requests_are_spent(tmp_path: Path) -> None:
    # Rows a failed read left incomplete re-read an annotation per check.
    backlog = Unread(3, 60)
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1, 2, 3))
        for run in (1, 2, 3):
            head = backlog.head(run)
            stored = await ledger.github_resource(REPO, CHECKS, head)
            assert stored is not None
            edited = replace(stored, complete=False)
            await ledger.run(
                "system",
                lambda uow, head=head, edited=edited: uow.save_github_resource(
                    REPO, CHECKS, head, edited
                ),
            )
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [1, 2]
        assert await attempts(ledger, backlog, 3) is None


async def test_the_sweep_adds_no_read_for_open_held_or_main_window_heads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Open PR on head 1, held merged PR on head 2, main's history on head 3 and its latest run
    # on head 4. Head 5 is unread: the one head by which the two arms differ.
    async def polled(directory: Path) -> list[list[str]]:
        backlog = Unread(5, 12, split=frozenset({1, 2, 3, 4}), main=(4, 3))
        async with sweeping(directory, backlog) as (ledger, poller, client, clock):
            await seed_heads(ledger, backlog, range(1, 6))
            await track(ledger, backlog, {1: (1, "open"), 2: (2, "merged")}, {2: f"{JUNIT_WAIT}8"})
            per_poll: list[list[str]] = []
            for _ in range(3):
                await next_poll(poller, client, clock, backlog)
                per_poll.append(sorted(backlog.reads))
            return per_poll

    for name in ("swept", "plain"):
        (tmp_path / name).mkdir()
    swept = await polled(tmp_path / "swept")

    async def disabled(*args: object) -> None:
        return None

    monkeypatch.setattr(GitHubDetailPoller, "_sweep_unread_heads", disabled)
    plain = await polled(tmp_path / "plain")
    backlog = Backlog(5, 12)
    own = [
        f"/commits/{backlog.head(5)}/check-runs",
        "/actions/runs",
        "/actions/runs/505/artifacts",
    ]
    assert swept[0] == sorted([*plain[0], *own])
    assert swept[1:] == plain[1:]


async def test_a_former_tip_with_a_run_still_in_progress_is_not_swept(tmp_path: Path) -> None:
    # Not a head the poll targets, and read again when its run completes.
    backlog = Unread(1, 3, main=(1,), unfinished=frozenset({1}))
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        await next_poll(poller, client, clock, backlog)
        stored = await ledger.github_resource(REPO, MAIN)
        assert stored is not None
        assert [row.fields["head_sha"] for row in stored.records] == [backlog.head(1)]
        assert not heads_read(backlog)
        assert await open_count(ledger, backlog, (1,)) == 3


async def test_a_completed_run_still_listed_outside_the_check_window_is_swept(
    tmp_path: Path,
) -> None:
    # A completed success of the configured workflow stays listed but is no head the poll
    # reads. A listing that never changes must not hold its lookups open.
    backlog = Unread(1, 3, workflow=(1,))
    async with sweeping(tmp_path, backlog, ci_workflow="ci.yml") as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [1]
        assert await open_count(ledger, backlog, (1,)) == 0


async def test_a_lookup_open_only_in_the_kept_failures_is_ended(tmp_path: Path) -> None:
    # GitHub no longer lists the failed check whose lookup is open: only the head's kept
    # failures hold it. The sweep still finds the head and ends it.
    backlog = Unread(1, 1)
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        head = backlog.head(1)
        seeded = await ledger.github_resource(REPO, CHECKS, head)
        assert seeded is not None
        (listed,) = seeded.records
        fields = {**listed.fields, "id": 999, "name": "gone"}
        gone = {"fields": fields, "details": {**listed.details, "junit_state": "deferred"}}
        settled = replace(listed, details={**listed.details, "junit_state": "no_report"})
        history = {"999": gone}
        stored = replace(seeded, records=(settled,), attributes={"prior_failures": history})
        await ledger.run("system", lambda uow: uow.save_github_resource(REPO, CHECKS, head, stored))
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [1]
        read = await ledger.github_resource(REPO, CHECKS, head)
        assert read is not None
        details = read.attributes["prior_failures"]["999"]["details"]
        assert (details["junit_state"], details["junit_failure"]) == (
            "unreadable",
            "not read again: no pull request reads this head any longer",
        )
        await next_poll(poller, client, clock, backlog)
        assert not heads_read(backlog)


@pytest.mark.parametrize("broken", [False, True])
async def test_an_unread_heads_open_lookup_of_a_passed_check_is_read(
    tmp_path: Path, broken: bool
) -> None:
    # A passed check's lookup, opened as a recovery the default branch no longer lists.
    backlog = Unread(1, 2, passed=frozenset({1}))
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        assert await open_count(ledger, backlog, (1,)) == 2
        if broken:
            backlog.broken = {"/artifacts": 500}
        await next_poll(poller, client, clock, backlog)
        assert [p for p in backlog.reads if p.endswith("/artifacts")]
        details = await head_details(ledger, backlog, 1)
        if broken:
            assert_closed(details)
        else:
            assert [row.get("junit_state") for row in details] == ["no_report"] * 2


async def test_a_head_left_waiting_comes_before_one_that_became_unread_later(
    tmp_path: Path,
) -> None:
    # Head 3 gets two of its six lookups after head 2 takes six. Head 1, whose SHA sorts first
    # and which was never visited, becomes unread only then: head 3 still comes first.
    backlog = Unread(3, 6, split=frozenset({1, 2, 3}))
    async with sweeping(tmp_path, backlog) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (2, 3))
        await next_poll(poller, client, clock, backlog)
        assert await open_count(ledger, backlog, (3,)) == 4
        await seed_heads(ledger, backlog, (1,))
        await next_poll(poller, client, clock, backlog)
        assert heads_read(backlog) == [3, 1]
        assert await open_count(ledger, backlog, (3,)) == 0
        assert await attempts(ledger, backlog, 1) == 0  # now it is the one left waiting


@pytest.mark.parametrize("failing", ["main", "ci", "reduced"])
async def test_the_sweep_waits_for_a_full_pass_that_read_main(tmp_path: Path, failing: str) -> None:
    backlog = Unread(1, 3)
    workflow = "ci.yml" if failing == "ci" else None
    async with sweeping(tmp_path, backlog, ci_workflow=workflow) as (ledger, poller, client, clock):
        await seed_heads(ledger, backlog, (1,))
        if failing == "main":
            backlog.broken = {"/branches/trunk": 500}
        if failing == "ci":
            backlog.broken = {"/ci.yml/runs": 500}
        if failing == "reduced":
            await poller._poll_resources(client, "fixture", live=frozenset())  # pyright: ignore[reportPrivateUsage]
        else:
            await next_poll(poller, client, clock, backlog)
        assert not heads_read(backlog)
        assert await open_count(ledger, backlog, (1,)) == 3


@pytest.mark.parametrize("kind", ["sqlite", "memory"])
async def test_the_unread_selection(tmp_path: Path, kind: str) -> None:
    store: Store = SqliteStore("fixture", tmp_path) if kind == "sqlite" else MemoryStore("fixture")
    if isinstance(store, SqliteStore):
        await store.migrate()
    clock = FixedClock()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    backlog = Backlog(20, 1)

    def head(run: int) -> str:
        return backlog.head(run)

    async def stored(run: int, state: str | None, history: dict[str, Any] | None = None) -> None:
        details: dict[str, Any] = {"pull_numbers": []}
        if state is not None:
            details["junit_state"] = state
        fields = {"id": run, "name": "test", "head_sha": head(run), "status": "completed"}
        row = GitHubRecord(str(run), "check_run", fields, details=details)
        kept = {"prior_failures": history} if history else {}
        resource = GitHubResource((row,), attributes=kept)
        await ledger.run(
            "system", lambda uow: uow.save_github_resource(REPO, CHECKS, head(run), resource)
        )

    async def selected(*excluded: int) -> list[int]:
        heads = await ledger.github_unread_junit_heads(REPO, {head(run) for run in excluded})
        return [int(sha, 16) for sha in heads]

    try:
        await ledger.set_github_error(None)
        for run, state in enumerate((None, "no_report", "unreadable"), start=1):
            await stored(run, state)  # nothing open
        assert await selected() == []
        # An open lookup among the kept failures alone is found too.
        history = {"99": {"fields": {}, "details": {"junit_state": "retry_deferred"}}}
        await stored(3, "no_report", history)
        assert await selected() == [3]
        await stored(3, "unreadable")
        for run, state in enumerate(JUNIT_OPEN_STATES, start=4):
            await stored(run, state)
        assert await selected() == [4, 5, 6, 7]
        for run in range(8, 17):
            await stored(run, "deferred")
        # PRs that read their head: open, held, released, passes used up, awaiting review, a
        # failed read, no read yet, and an old revision's stamp. And one marked done.
        marks = [None, f"{JUNIT_WAIT}3", JUNIT_RELEASED, JUNIT_WAIT_ENDED, REVIEW_WAIT, "", None]
        await track(
            ledger,
            backlog,
            {
                8: (8, "open"),
                **{number: (number, "merged") for number in range(9, 16)},
                16: (16, "closed"),
            },
            {**dict(zip(range(9, 15), marks[1:], strict=True)), 15: "2026-11-01T00:00:00Z:1"},
        )
        assert await selected(4, 5, 6, 7) == [16]
        await track(ledger, backlog, {17: (16, "open")})  # another PR now reads head 16
        assert await selected(4, 5, 6, 7) == []
        # Never visited first, then the head visited longest ago.
        for run, at in ((4, "2026-11-22T12:00:02Z"), (5, "2026-11-22T12:00:01Z")):
            cursor = FetchCursor("", at, 2)
            scope = f"{UNREAD_HEAD_PREFIX}{head(run)}"
            await ledger.run(
                "system",
                lambda uow, scope=scope, cursor=cursor: uow.save_fetch_cursor(REPO, scope, cursor),
            )
        assert await selected() == [6, 7, 5, 4]
        assert await selected(6) == [7, 5, 4]
        # A head left waiting comes before them all, however lately it was visited.
        scope = f"{UNREAD_HEAD_PREFIX}{head(4)}"
        waiting = FetchCursor(UNREAD_HEAD_NEXT, "2026-11-22T12:00:03Z", 2)
        await ledger.run("system", lambda uow: uow.save_fetch_cursor(REPO, scope, waiting))
        assert await selected() == [4, 6, 7, 5]
    finally:
        await ledger.stop()
        if isinstance(store, SqliteStore):
            await store.close()


async def test_selecting_unread_heads_reads_only_the_rows_with_open_lookups(
    tmp_path: Path,
) -> None:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    await store.close()
    parameters = {
        "repository": REPO,
        "prefix": PULL_DETAIL_ATTEMPT_PREFIX,
        "unread_prefix": UNREAD_HEAD_PREFIX,
        "next": UNREAD_HEAD_NEXT,
        "heads": "[]",
        "limit": UNREAD_JUNIT_HEAD_BUDGET,
    }
    with closing(sqlite3.connect(store.path)) as db:
        plan = db.execute("EXPLAIN QUERY PLAN " + UNREAD_JUNIT_HEADS.text, parameters).fetchall()
    steps = [row[3] for row in plan]
    assert [step for step in steps if "res " in step] == [
        "SEARCH res USING INDEX github_checks_open_junit (repository=?)"
    ], steps
    # Each such head looks up only the pull requests that point at it.
    (pulls,) = [step for step in steps if step.startswith("SEARCH pr ") or "SCAN pr" in step]
    assert "ix_github_pull_head (repository=? AND head_sha=?)" in pulls, steps


async def test_the_upgrade_makes_stored_unread_heads_selectable(tmp_path: Path) -> None:
    # A database at 0029 with its rows already stored: a closed PR marked done and a head no PR
    # points at, both with an open lookup, and a head whose reads have ended.
    prior = alembic_config(_migrations_at(tmp_path / "before", "0029"))
    store = SqliteStore("demo", tmp_path)
    try:
        await upgrade_to_head(store._engine, prior)  # pyright: ignore[reportPrivateUsage]
        done, orphan, settled = ("1" * 40, "2" * 40, "3" * 40)
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute(
                "INSERT INTO github_pull_requests (repository, number, branch, head_sha, "
                "head_repository, state, updated_at, as_of, complete, version) "
                "VALUES (?, 1, 'b', ?, ?, 'closed', ?, ?, 1, 1)",
                (REPO, done, REPO, STAMP, STAMP),
            )
            db.execute(
                "INSERT INTO github_fetch_cursors (repository, resource, watermark, as_of, "
                "generation) VALUES (?, 'pull_details/1', ?, ?, 1)",
                (REPO, f"{STAMP}:1", STAMP),
            )
            for head, junit in (
                (done, "deferred"),
                (orphan, "unavailable"),
                (settled, "no_report"),
            ):
                records = json.dumps([{"details": {"junit_state": junit}}])
                db.execute(
                    "INSERT INTO github_resources (repository, resource, scope, records, "
                    "attributes, complete, generation, as_of) "
                    "VALUES (?, 'checks', ?, ?, '{}', 1, 1, ?)",
                    (REPO, head, records, STAMP),
                )
        await store.migrate()
        assert await store.github_unread_junit_heads(REPO, ()) == (done, orphan)
    finally:
        await store.close()
