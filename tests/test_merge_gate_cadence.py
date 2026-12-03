"""The merge gate stays steady across polling cycles on a busy repository.

These tests run the real poll loop (``GitHubPoller.run``) against the in-memory repository of
the Epic 4 acceptance tests. The test clock advances with every request, so a slow GitHub makes
a long detail pass, and the loop's sleeps advance it too, which lets the gate be judged at every
point in a cycle.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

import test_merge_controller_e2e as e2e
from fakes import FixedClock
from patience import while_progressing
from plotroom.adapters import github as github_module
from plotroom.adapters.github import github_secret_name, repository_client
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.core.events import format_time
from plotroom.core.github import DETAILS, FetchRetry, PullRequest
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import POLL_CYCLE
from test_merge_controller_e2e import (
    LATER,
    Pull,
    Repository,
    running_daemon,
)

POLL = 60
WINDOW = timedelta(seconds=2 * POLL)
OPEN = 8
MERGED = 40  # merged pull requests whose merge records the backfill is still reading
TARGET = 1


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> Repository:
    """The in-memory repository, served to the real poll loop."""
    monkeypatch.delenv(github_secret_name("epic4"), raising=False)
    return Repository()


class Observer:
    """Judges the gate for one PR from inside the loop's sleeps and the detail pass."""

    def __init__(self, repository: Repository, clock: FixedClock) -> None:
        self.repository = repository
        self.clock = clock
        self.ledger: Ledger | None = None
        self.codes: list[str] = []
        self.reasons: list[tuple[str, ...]] = []  # every reason code of every judgment
        self.cycle_of: list[int] = []  # the cycle each judgment was made in
        self.delays: list[float] = []
        self.cycles = 0
        self.recorded: list[float | None] = []  # the period the gate was told, at each sleep
        self.in_progress: list[bool] = []  # whether a cycle was still marked in progress
        self.stop_after = 0
        self.finished = asyncio.Event()
        self.release = asyncio.Event()

    async def judge(self) -> str:
        assert self.ledger is not None
        verdict = await self.ledger.merge_gate("clerk", TARGET)
        code = verdict.reasons[0].code if verdict.reasons else verdict.verdict
        self.codes.append(code)
        self.reasons.append(tuple(reason.code for reason in verdict.reasons))
        self.cycle_of.append(self.cycles)
        return code

    def after_first_cycle(self) -> set[str]:
        """The codes judged once one full cycle has finished."""
        return {code for code, cycle in zip(self.codes, self.cycle_of, strict=True) if cycle >= 1}

    async def sleep(self, delay: float) -> None:
        """Stand in for the loop's sleep: step the test clock, judging the gate every 10 s."""
        self.delays.append(delay)
        self.cycles += 1
        assert self.ledger is not None
        told = await self.ledger.github_resource(
            self.ledger.github_repository or "", POLL_CYCLE, ""
        )
        self.recorded.append(told.attributes.get("period") if told is not None else None)
        self.in_progress.append(told is not None and "began" in told.attributes)
        await self.judge()
        remaining = delay
        while remaining > 0:
            step = min(10.0, remaining)
            self.clock.advance(step)
            remaining -= step
            await self.judge()
        if self.cycles >= self.stop_after:
            self.finished.set()
            await self.release.wait()
            self.release.clear()


async def finished_in_time(observer: Observer) -> None:
    """Wait for the cycles asked for. The test clock owns the time; the wait is CPU work.

    Each judgment and each request is progress, so only a loop that stops doing either fails.
    """
    await while_progressing(
        observer.finished.wait(),
        lambda: (len(observer.codes), observer.repository.request_count),
    )


def slow_github(
    monkeypatch: pytest.MonkeyPatch, repository: Repository, clock: FixedClock, latency: float
) -> Observer:
    repository.request_clock = clock
    repository.request_latency = latency
    observer = Observer(repository, clock)

    def client(credential: Any, *, transport: httpx.AsyncBaseTransport | None = None):
        return repository_client(credential, transport=httpx.MockTransport(repository.handle))

    monkeypatch.setattr(github_module, "repository_client", client)
    monkeypatch.setattr(github_module, "_sleep", observer.sleep)

    original = GitHubDetailPoller._poll_pull_details  # pyright: ignore[reportPrivateUsage]

    async def judged_before_each_pull(
        self: GitHubDetailPoller,
        client: httpx.AsyncClient,
        token: str,
        pull: PullRequest,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        # Mid-pass: the pull requests visited later wait while earlier ones are read.
        if observer.ledger is not None:
            await observer.judge()
        await original(self, client, token, pull, *args, **kwargs)

    monkeypatch.setattr(GitHubDetailPoller, "_poll_pull_details", judged_before_each_pull)
    return observer


def busy_repository(repository: Repository) -> None:
    repository.add(
        *(Pull(number, checks=(None, "success")) for number in range(1, OPEN + 1)),
        *(Pull(number, merge_commit=f"{number:040x}") for number in range(101, 101 + MERGED)),
    )


async def run_cycles(
    tmp_path: Path,
    observer: Observer,
    cycles: int,
    *,
    finish: Callable[[], Awaitable[None]] | None = None,
) -> None:
    observer.stop_after = cycles
    async with running_daemon(
        tmp_path, clock=observer.clock, poll_seconds=POLL, max_age=WINDOW
    ) as (daemon, *_):
        observer.ledger = daemon.ledgers["epic4"]
        await finished_in_time(observer)
        if finish is not None:
            await finish()


async def test_a_slow_pass_does_not_flip_the_verdict_between_pending_and_stale(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    # 0.5 s a request makes a detail pass of about 70 s: longer than the poll interval, yet
    # well inside the freshness window, so the evidence is still current when polling keeps up.
    observer = slow_github(monkeypatch, repository, clock, 0.5)
    await run_cycles(tmp_path, observer, 5)
    assert set(observer.codes) == {"checks_pending"}
    assert min(observer.delays) < POLL  # the pass's own time counted against the interval
    assert max(observer.delays) <= POLL
    assert min(observer.delays) >= POLL / 4  # a long pass never makes the loop spin


async def test_the_gate_gives_its_final_verdict_when_ci_ends(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 0.5)

    observer.stop_after = 4
    async with running_daemon(tmp_path, clock=clock, poll_seconds=POLL, max_age=WINDOW) as (
        daemon,
        *_,
    ):
        observer.ledger = daemon.ledgers["epic4"]
        await finished_in_time(observer)
        assert set(observer.codes) == {"checks_pending"}
        # CI finishes. The loop reads it on its next cycle and the verdict is final.
        repository.pulls[TARGET].checks = ("success", "success")
        observer.codes.clear()
        observer.finished.clear()
        observer.stop_after = observer.cycles + 3
        observer.release.set()
        await finished_in_time(observer)
        assert set(observer.codes) <= {"checks_pending", "MERGE"}
        assert observer.codes[-1] == "MERGE"


async def test_a_cycle_past_the_cap_still_refuses(
    tmp_path: Path,
    repository: Repository,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    # 8 s a request makes a cycle of more than ten minutes at 60 s: the window can stretch only
    # to its 15 minute cap, so polling cannot keep up and the gate refuses honestly.
    observer = slow_github(monkeypatch, repository, clock, 8.0)
    with caplog.at_level(logging.WARNING, logger="plotroom.github"):
        await run_cycles(tmp_path, observer, 3)
    assert {"pr_stale", "checks_stale"} & observer.after_first_cycle()
    assert min(observer.delays) >= POLL / 4
    messages = [record.getMessage() for record in caplog.records]
    assert any("freshness window" in message and "refuses" in message for message in messages)


async def test_evidence_older_than_the_stretched_window_still_refuses(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 2.0)

    async def polling_stops() -> None:
        assert observer.after_first_cycle() == {"checks_pending"}
        period = observer.recorded[-1]
        assert period is not None
        assert period > 2 * POLL
        # The poller dies: the stretched window (twice the measured period) runs out.
        clock.advance(2 * period + 10)
        assert await observer.judge() in {"pr_stale", "checks_stale"}
        clock.advance(3600)  # and the pull request row's longer window runs out too
        assert await observer.judge() in {"pr_stale", "checks_stale"}

    await run_cycles(tmp_path, observer, 4, finish=polling_stops)


async def test_one_fast_cycle_does_not_shrink_the_window(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 2.0)
    observer.stop_after = 3
    async with running_daemon(tmp_path, clock=clock, poll_seconds=POLL, max_age=WINDOW) as (
        daemon,
        *_,
    ):
        observer.ledger = daemon.ledgers["epic4"]
        await finished_in_time(observer)
        assert (observer.recorded[-1] or 0) > 2 * POLL
        # GitHub speeds up. The next cycles are quick, yet the longest of the last few counts.
        repository.request_latency = 0.006
        observer.codes.clear()
        observer.cycle_of.clear()
        observer.finished.clear()
        observer.stop_after = observer.cycles + 3
        observer.release.set()
        await finished_in_time(observer)
        assert (observer.recorded[-1] or 0) > 2 * POLL  # the slow cycles are still remembered
        assert set(observer.codes) == {"checks_pending"}
        # Once the slow cycles leave the record, the window returns to the configured one.
        observer.finished.clear()
        observer.stop_after = observer.cycles + 4
        observer.release.set()
        await finished_in_time(observer)
        assert observer.recorded[-1] == POLL


async def test_an_untouched_pull_request_row_outlives_a_return_to_fast_cycles(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The merged pull requests are newer than the open ones by more than the poll overlap, so
    # an incremental poll never rereads the open rows: only a full walk refreshes them.
    monkeypatch.setattr(e2e, "LATER", "2026-11-22T12:30:00Z")
    clock = FixedClock(datetime.fromisoformat("2026-11-22T12:40:00Z"))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 2.0)
    observer.stop_after = 14  # more than an hour of slow cycles, with no full walk between
    async with running_daemon(
        tmp_path,
        clock=clock,
        poll_seconds=POLL,
        max_age=WINDOW,
        pull_max_age=timedelta(seconds=62 * POLL),  # as the configuration sets it
    ) as (
        daemon,
        *_,
    ):
        observer.ledger = daemon.ledgers["epic4"]
        await finished_in_time(observer)
        assert (clock.now() - datetime.fromisoformat(LATER)).total_seconds() > 3720
        assert observer.after_first_cycle() == {"checks_pending"}
        # GitHub speeds up. The row is as old as the slow cycles were long, so the window the
        # recent cycles earn is too short for it; the span since the last walk covers it.
        repository.request_latency = 0.006
        observer.finished.clear()
        observer.stop_after = observer.cycles + 8
        observer.release.set()
        await finished_in_time(observer)
        assert observer.after_first_cycle() == {"checks_pending"}
        assert observer.recorded[-1] == POLL


async def test_overrunning_cycles_are_reported_at_most_once_per_interval(
    tmp_path: Path,
    repository: Repository,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 2.0)
    with caplog.at_level(logging.WARNING, logger="plotroom.github"):
        await run_cycles(tmp_path, observer, 8)
    reports = [
        record.getMessage()
        for record in caplog.records
        if "freshness window" in record.getMessage()
    ]
    assert 2 <= len(reports) < 8  # each cycle overruns, yet only one report an interval
    assert all("stretches to" in report for report in reports)  # the window fits: not refusing
    assert not reports[0].startswith("1 GitHub") or len(reports) > 1
    assert any(not report.startswith("1 GitHub") for report in reports[1:])  # a count, not one


async def test_a_wall_clock_stepped_back_does_not_lengthen_the_wait(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, -2.0)  # every request steps it back
    await run_cycles(tmp_path, observer, 2)
    assert set(observer.delays) == {POLL}


async def test_a_cooldown_begun_by_the_detail_pass_is_waited_out_after_it(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    observer = slow_github(monkeypatch, repository, clock, 0.5)
    detail_poll = GitHubDetailPoller.poll
    limited = False

    async def rate_limited_once(self: GitHubDetailPoller, client: httpx.AsyncClient) -> None:
        nonlocal limited
        await detail_poll(self, client)
        if not limited:
            limited = True
            until = format_time(clock.now() + timedelta(seconds=30))
            await self.ledger.run(
                "system",
                lambda uow: uow.save_fetch_retry(
                    self.api.repository, DETAILS, FetchRetry(until, 60)
                ),
            )

    monkeypatch.setattr(GitHubDetailPoller, "poll", rate_limited_once)
    await run_cycles(tmp_path, observer, 2)
    # Not the 15 s rest of a 70 s pass: the loop must not wake into the cooldown and skip a poll.
    assert observer.delays[0] >= POLL
    assert observer.recorded[0] is None  # a cooldown says nothing about how long a cycle takes
    assert observer.in_progress[0] is False  # and the cycle is no longer in progress


async def test_a_cycle_slower_than_the_window_does_not_flip_the_verdict(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    # 2 s a request makes a full cycle of about 280 s at the default 60 s poll: more than twice
    # the 120 s window, as on a repository with 35 to 50 checks per pull request.
    observer = slow_github(monkeypatch, repository, clock, 2.0)
    await run_cycles(tmp_path, observer, 6)
    assert observer.in_progress == [False] * 6  # no cycle is left marked in progress
    assert max(observer.delays) <= POLL  # the loop already holds the cadence
    # The first cycle has no measure to go by; after it the gate holds one answer.
    assert observer.after_first_cycle() == {"checks_pending"}


def first_cycle_codes(observer: Observer) -> list[str]:
    return [
        code for code, cycle in zip(observer.codes, observer.cycle_of, strict=True) if cycle < 1
    ]


async def test_the_gate_is_steady_through_the_first_cycle_before_any_period_is_measured(
    tmp_path: Path, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    # A cold start: the ledger holds no poll_cycle measure, and the first cycle takes about 280 s
    # against a 120 s window, so the gate may only go by how long the cycle in progress has run.
    # Before the first detail pass publishes the PR's CI evidence an unavailable or unreadable
    # refusal is correct; once it has, the answer is checks_pending and never stale.
    observer = slow_github(monkeypatch, repository, clock, 2.0)
    await run_cycles(tmp_path, observer, 1)
    assert observer.ledger is not None
    first = first_cycle_codes(observer)
    assert len(first) > 3
    assert not {"pr_stale", "checks_stale"} & set(first), first
    published = first.index("checks_pending")  # the evidence is there from this judgment on
    assert set(first[published:]) == {"checks_pending"}, first
    # The cycle's own measure replaces the lower bound and removes the mark of a cycle in progress.
    assert observer.in_progress == [False]
