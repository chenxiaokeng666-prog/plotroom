"""A kept job log is deleted once nothing can reach it, after a grace period."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters import github as github_module
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import PULL_REQUESTS, FetchRetry, PullRequest
from plotroom.core.github_projection import MAIN_CI, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.log_retention import LOG_GRACE, SWEEP_BATCH, KeptLog, sweep_job_logs
from plotroom.core.main_red import JOB_LOGS, MAIN_RED
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.next_items import ack
from plotroom.core.unit_of_work import UnitOfWork
from test_main_red import run_record
from test_worker_ci import (
    API,
    CHECKS_AT_HEAD,
    HEAD,
    NOW,
    OTHER_HEAD,
    REPO,
    lane,
    poller,
    pull,
    refused,
    seed,
    serve_logs,
)


async def build(tmp_path: Path) -> tuple[Ledger, SqliteStore, FixedClock]:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    clock = FixedClock(datetime.fromisoformat(NOW))
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=GatePolicy(ignore_checks=("Merge gate",), ci_workflow="ci.yml"),
    )
    ledger.start()
    await ledger.set_github_error(None)
    return ledger, store, clock


def closed(number: int, branch: str, head: str = HEAD) -> PullRequest:
    return replace(pull(number, branch, head), state="closed")


class Turned(Exception):
    """Ends the poll loop where it would sleep."""


async def daemon_cycle(
    ledger: Ledger,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    after_pull: Callable[[httpx.AsyncClient], Awaitable[None]] | None = None,
) -> None:
    """One turn of the daemon's own poll loop, in a cooldown, where any request fails the test.

    With ``after_pull``, the list poll is taken to have committed, and that is the detail pass.
    """
    until = format_time(clock.now() + timedelta(hours=1))
    await ledger.run(
        "system", lambda uow: uow.save_fetch_retry(REPO, PULL_REQUESTS, FetchRetry(until, 60))
    )

    def request(sent: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a request was sent: {sent.url}")

    @asynccontextmanager
    async def client(*_: object) -> AsyncGenerator[httpx.AsyncClient]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as made:
            yield made

    async def turned(_: float) -> None:
        raise Turned

    poller_ = GitHubPoller(
        ledger,
        clock,
        REPO,
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        PullRequestFetcher(API, REPO),
        60,
    )

    async def committed(_self: GitHubPoller, _client: httpx.AsyncClient) -> bool:
        return True

    with monkeypatch.context() as patched:
        if after_pull is not None:
            patched.setattr(GitHubPoller, "poll", committed)
        patched.setattr(github_module, "repository_client", client)
        patched.setattr(github_module, "_sleep", turned)
        with pytest.raises(Turned):
            await poller_.run(after_pull)
    await ledger.run("system", lambda uow: uow.save_fetch_retry(REPO, PULL_REQUESTS, None))


async def test_the_daemon_deletes_the_log_of_a_closed_pull_request_after_the_grace_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        await seed(
            ledger,
            lanes=(lane("l1", "w", "feature/w"),),
            pulls=(pull(5, "feature/w"),),
            checks={HEAD: CHECKS_AT_HEAD},
        )
        seen: list[int] = []
        details = poller(ledger, monkeypatch)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await details.poll(client)
        await seed(ledger, pulls=(closed(5, "feature/w"),))
        await daemon_cycle(ledger, clock, monkeypatch)
        clock.advance(timedelta(hours=23).total_seconds())
        await daemon_cycle(ledger, clock, monkeypatch)
        # Still within the grace period: the clerk reads it, the worker no longer may.
        assert (await ledger.read_job_log("clerk", 12))["job"] == 12
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
        clock.advance(timedelta(hours=2).total_seconds())
        await daemon_cycle(ledger, clock, monkeypatch)
        assert await refused(ledger.read_job_log("clerk", 12)) == "not_found"
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await details.poll(client)
        assert seen == [12]  # nothing the poller wants was deleted: it is not read again
    finally:
        await ledger.stop()
        await store.close()


PAST_GRACE = (LOG_GRACE + timedelta(minutes=1)).total_seconds()


async def keep(ledger: Ledger, job: str, **attributes: str) -> None:
    kept = GitHubResource((), attributes={"job": int(job), "text": "boom", **attributes})
    await ledger.run("system", lambda uow: uow.save_github_resource(REPO, JOB_LOGS, job, kept))


async def sweep(ledger: Ledger) -> None:
    await ledger.run("system", lambda uow: sweep_job_logs(uow, REPO))


async def kept(ledger: Ledger) -> dict[str, KeptLog]:
    logs = await ledger.run("system", lambda uow: uow.kept_job_logs(REPO, "", "~", 10_000))
    return {log.scope: log for log in logs}


async def test_a_log_on_an_open_pull_requests_head_stays_whoever_owns_it(tmp_path: Path) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        await seed(ledger, pulls=(pull(5, "feature/nobody"),), checks={HEAD: CHECKS_AT_HEAD})
        await keep(ledger, "12", run="501", pull_head_sha=HEAD)
        await keep(ledger, "31", run="502", pull_head_sha=OTHER_HEAD)  # a head no PR is on now
        await sweep(ledger)
        clock.advance(PAST_GRACE)
        await sweep(ledger)
        assert set(await kept(ledger)) == {"12"}
        assert (await ledger.read_job_log("orchestrator", 12))["text"] == "boom"
        assert await refused(ledger.read_job_log("worker:w", 12)) == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_a_log_reachable_again_gets_a_whole_grace_period_when_it_is_lost_again(
    tmp_path: Path,
) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        await seed(ledger, pulls=(closed(5, "feature/w"),))
        await keep(ledger, "12", run="501", pull_head_sha=HEAD)
        await sweep(ledger)
        assert (await kept(ledger))["12"].unreachable_since == NOW
        await seed(ledger, pulls=(pull(5, "feature/w"),))
        clock.advance(PAST_GRACE)
        await sweep(ledger)
        assert (await kept(ledger))["12"].unreachable_since == ""
        await seed(ledger, pulls=(closed(5, "feature/w"),))
        await sweep(ledger)
        clock.advance(LOG_GRACE.total_seconds() - 1)
        await sweep(ledger)
        assert "12" in await kept(ledger)
        clock.advance(1)
        await sweep(ledger)
        assert await kept(ledger) == {}
    finally:
        await ledger.stop()
        await store.close()


async def test_a_red_main_log_stays_until_the_item_clears_and_the_grace_period_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store, clock = await build(tmp_path)

    async def main_runs(conclusion: str, run: int) -> None:
        resource = GitHubResource(
            (run_record(conclusion, run=run),),
            attributes={"branch": "main", "head_sha": HEAD, "workflow": "ci.yml"},
            as_of=format_time(clock.now()),
        )
        await ledger.run(
            "system", lambda uow: uow.save_github_resource(REPO, MAIN_CI, "", resource)
        )

    try:
        await main_runs("failure", 100)
        seen: list[int] = []
        details = poller(ledger, monkeypatch)
        async with httpx.AsyncClient(transport=serve_logs(monkeypatch, seen)) as client:
            await details.poll(client)
            assert seen == [7]
            # Of the item's run though the item does not list it; and listed, though kept from
            # another run.
            await keep(ledger, "900", run="100/1")
            await keep(ledger, "7", run="99/1")
            await keep(ledger, "800", run="99/1")  # neither
            await sweep(ledger)
            clock.advance(PAST_GRACE)
            await sweep(ledger)
            await details.poll(client)
            assert set(await kept(ledger)) == {"7", "900"}

            async def acknowledge(uow: UnitOfWork) -> None:
                [subject] = await uow.active_item_subjects(MAIN_RED)
                item = await uow.active_item(MAIN_RED, subject)
                assert item is not None
                assert (await ack(uow, {"item": item.id}))["state"] == "snoozed"

            await ledger.run("system", acknowledge)
            clock.advance(PAST_GRACE)
            await sweep(ledger)
            await details.poll(client)
            assert set(await kept(ledger)) == {"7", "900"}

            await main_runs("success", 101)
            await details.poll(client)  # clears the item
            await sweep(ledger)
            assert (await ledger.read_job_log("clerk", 7))["text"] == "boom"
            clock.advance(PAST_GRACE)
            await sweep(ledger)
            await details.poll(client)
        assert await kept(ledger) == {}
        assert seen == [7]
    finally:
        await ledger.stop()
        await store.close()


async def test_each_sweep_looks_at_one_batch_and_reaches_every_log(tmp_path: Path) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        jobs = [str(1000 + n) for n in range(2 * SWEEP_BATCH + 5)]
        for job in jobs:
            await keep(ledger, job, run="501", pull_head_sha=OTHER_HEAD)

        async def marked() -> int:
            return sum(bool(log.unreachable_since) for log in (await kept(ledger)).values())

        for expected in (SWEEP_BATCH, 2 * SWEEP_BATCH, len(jobs)):
            await sweep(ledger)
            assert await marked() == expected
        clock.advance(PAST_GRACE)
        for left in (SWEEP_BATCH + 5, 5, 0):
            await sweep(ledger)
            assert len(await kept(ledger)) == left
        # A round that ended exactly on a full batch starts over in the same sweep.
        for job in jobs[:SWEEP_BATCH]:
            await keep(ledger, job, run="501", pull_head_sha=OTHER_HEAD)
        await sweep(ledger)
        clock.advance(PAST_GRACE)
        await sweep(ledger)
        assert await kept(ledger) == {}
    finally:
        await ledger.stop()
        await store.close()


async def test_new_logs_arriving_during_a_round_do_not_keep_the_sweep_from_old_ones(
    tmp_path: Path,
) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        newest = 1000

        async def arrive(count: int) -> None:
            nonlocal newest
            for _ in range(count):
                newest += 1
                await keep(ledger, str(newest), run="501", pull_head_sha=OTHER_HEAD)

        await arrive(SWEEP_BATCH + 5)
        first = "1001"
        await sweep(ledger)
        clock.advance(PAST_GRACE)
        # As many new logs as a sweep looks at arrive before each one, for good.
        for _ in range(4):
            await arrive(SWEEP_BATCH)
            await sweep(ledger)
        assert first not in await kept(ledger)
    finally:
        await ledger.stop()
        await store.close()


async def test_a_pull_request_reopened_and_closed_between_two_looks_starts_the_grace_again(
    tmp_path: Path,
) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        await seed(ledger, pulls=(closed(5, "feature/w"),))
        await keep(ledger, "12", run="501", pull_head_sha=HEAD)
        await sweep(ledger)
        # 23 hours on it is reopened and closed again, and no sweep sees it open.
        clock.advance(timedelta(hours=23).total_seconds())
        again = replace(closed(5, "feature/w"), updated_at=format_time(clock.now()))
        await seed(ledger, pulls=(again,))
        clock.advance(timedelta(hours=2).total_seconds())
        await sweep(ledger)
        assert "12" in await kept(ledger)
        clock.advance(LOG_GRACE.total_seconds())
        await sweep(ledger)
        assert await kept(ledger) == {}
    finally:
        await ledger.stop()
        await store.close()


async def test_the_sweep_sees_the_red_main_item_the_same_cycles_detail_pass_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, store, clock = await build(tmp_path)
    try:
        await keep(ledger, "7", run="100/1")
        await sweep(ledger)
        clock.advance(PAST_GRACE)

        # The run decides main again: the detail pass finds its log kept and raises its item.
        async def detail_pass(_: httpx.AsyncClient) -> None:
            assert "7" in await kept(ledger)
            await ledger.run(
                "system",
                lambda uow: uow.raise_item(MAIN_RED, "100/1", "orchestrator", {"jobs": []}),
            )

        await daemon_cycle(ledger, clock, monkeypatch, detail_pass)
        assert (await kept(ledger))["7"].unreachable_since == ""
    finally:
        await ledger.stop()
        await store.close()
