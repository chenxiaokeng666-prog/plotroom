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

from fakes import FixedClock
from plotroom.adapters import github as github_module
from plotroom.adapters.github import github_secret_name, repository_client
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.core.events import format_time
from plotroom.core.github import DETAILS, FetchRetry, PullRequest
from plotroom.core.ledger import Ledger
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
        self.delays: list[float] = []
        self.cycles = 0
        self.stop_after = 0
        self.finished = asyncio.Event()
        self.release = asyncio.Event()

    async def judge(self) -> str:
        assert self.ledger is not None
        verdict = await self.ledger.merge_gate("clerk", TARGET)
        code = verdict.reasons[0].code if verdict.reasons else verdict.verdict
        self.codes.append(code)
        return code

    async def sleep(self, delay: float) -> None:
        """Stand in for the loop's sleep: step the test clock, judging the gate every 10 s."""
        self.delays.append(delay)
        self.cycles += 1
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
        await asyncio.wait_for(observer.finished.wait(), 60)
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
        await asyncio.wait_for(observer.finished.wait(), 60)
        assert set(observer.codes) == {"checks_pending"}
        # CI finishes. The loop reads it on its next cycle and the verdict is final.
        repository.pulls[TARGET].checks = ("success", "success")
        observer.codes.clear()
        observer.finished.clear()
        observer.stop_after = observer.cycles + 3
        observer.release.set()
        await asyncio.wait_for(observer.finished.wait(), 60)
        assert set(observer.codes) <= {"checks_pending", "MERGE"}
        assert observer.codes[-1] == "MERGE"


async def test_evidence_older_than_the_window_still_refuses(
    tmp_path: Path,
    repository: Repository,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock(datetime.fromisoformat(LATER))
    busy_repository(repository)
    # 1.5 s a request makes a pass of more than three minutes: polling cannot keep up.
    observer = slow_github(monkeypatch, repository, clock, 1.5)
    with caplog.at_level(logging.WARNING, logger="plotroom.github"):
        await run_cycles(tmp_path, observer, 3)
    assert {"pr_stale", "checks_stale"} & set(observer.codes)
    assert min(observer.delays) >= POLL / 4
    assert any("freshness window" in record.getMessage() for record in caplog.records)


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
