"""The first pull request walk of a busy repository (#273): progress, quiet wakes and labels."""

import asyncio
import json
import threading
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from fakes import FixedClock
from patience import HANG_GUARD
from plotroom.adapters.github import (
    RECONCILE_EVERY,
    GitHubPoller,
    LocalGitHubCredential,
    PullRequestFetcher,
)
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.claims import CLAIM_OVERLAP, PR_CLAIM_OVERLAP
from plotroom.core.events import NewEvent, format_time
from plotroom.core.github import GITHUB_AS_OF_IS, PULL_BACKFILL, PULL_REQUESTS, FetchRetry
from plotroom.core.github_projection import FILES, GitHubRecord, GitHubResource, apply_resource
from plotroom.core.lane_merge_notice import LANE_MERGE_UNROUTED
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import (
    MERGE_OBSERVED,
    MERGE_VERDICT,
)
from plotroom.core.merge_gate import (
    GATE_AS_OF_IS,
    GatePolicy,
    GateSnapshot,
    _projection_reason,  # pyright: ignore[reportPrivateUsage]
    evaluate_gate,
)
from plotroom.core.outside_merge import PENDING_REVIEWS, pending_numbers
from plotroom.core.snapshot import render_snapshot
from plotroom.core.unit_of_work import UnitOfWork

REPO = "fixture/busy"
SECRET = "PLOTROOM_DEMO_GITHUB_TOKEN"
TOKEN = "fixture-token"
BRANCH = "shared"  # one lane owns it, so every later open pull request is a duplicate
PAGE_SIZE = 100
TOTAL = 250  # three pages
OPEN = TOTAL - TOTAL // 5
BASE = datetime.fromisoformat("2026-11-22T12:00:00+00:00")


def row(number: int, *, spacing: int = 1) -> dict[str, Any]:
    """Pull request ``number``; a higher number is older, so the list runs newest first."""
    stamp = format_time(BASE - timedelta(seconds=number * spacing))
    merged = number % 5 == 0
    return {
        "number": number,
        "state": "closed" if merged else "open",
        "merged_at": stamp if merged else None,
        "updated_at": stamp,
        "draft": False,
        "head": {"ref": BRANCH, "sha": f"{number:040x}", "repo": {"full_name": REPO}},
        "body": f"pull request {number}",
    }


@dataclass
class PagedGitHub:
    url: str = ""
    rows: list[dict[str, Any]] = field(
        default_factory=lambda: [row(number) for number in range(1, TOTAL + 1)]
    )
    send_last: bool = True
    fail_page: int | None = None
    fail_status: int = 500
    fail_headers: dict[str, str] = field(default_factory=lambda: dict[str, str]())
    hold_page: int | None = None
    held: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    requested: list[int] = field(default_factory=lambda: list[int]())

    @property
    def pages(self) -> int:
        return max(1, -(-len(self.rows) // PAGE_SIZE))


@pytest.fixture
def paged_github() -> Iterator[PagedGitHub]:
    data = PagedGitHub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            request = urlsplit(self.path)
            if request.path != f"/repos/{REPO}/pulls":
                self.send_error(404)
                return
            page = int(parse_qs(request.query).get("page", ["1"])[0])
            data.requested.append(page)
            if page == data.hold_page:
                data.held.set()
                data.release.wait(HANG_GUARD)
            if page == data.fail_page:
                self.send_response(data.fail_status)
                for key, value in data.fail_headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = (page - 1) * PAGE_SIZE
            payload = json.dumps(data.rows[start : start + PAGE_SIZE]).encode()
            self.send_response(200)
            links: list[str] = []
            if page < data.pages:
                links.append(f'<{data.url}/repositories/1/pulls?page={page + 1}>; rel="next"')
                if data.send_last:
                    links.append(f'<{data.url}/repositories/1/pulls?page={data.pages}>; rel="last"')
            if links:
                self.send_header("Link", ", ".join(links))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        data.url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield data
        finally:
            data.release.set()
            server.shutdown()
            thread.join()


@dataclass
class Rig:
    ledger: Ledger
    poller: GitHubPoller
    clock: FixedClock
    store: SqliteStore


def make_poller(ledger: Ledger, clock: FixedClock, url: str) -> GitHubPoller:
    return GitHubPoller(
        ledger,
        clock,
        REPO,
        LocalGitHubCredential(SECRET, {SECRET: TOKEN}, None),
        PullRequestFetcher(url, REPO),
        1,
    )


async def open_rig(tmp_path: Path, url: str, *, lane: bool = True) -> Rig:
    await asyncio.to_thread(tmp_path.mkdir, parents=True, exist_ok=True)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    clock = FixedClock()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"fixture", "other"}), github_repository=REPO),
        clock,
        github_repository=REPO,
        live_merge_controller=True,
    )
    ledger.start()
    if lane:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "start",
            {"lane": "lane", "worker": "fixture", "branch": BRANCH, "work_items": []},
        )
    return Rig(ledger, make_poller(ledger, clock, url), clock, store)


async def close_rig(rig: Rig) -> None:
    await rig.ledger.stop()
    await rig.store.close()


async def wakes_after(ledger: Ledger, cursor: int) -> int:
    """How often a client that re-waits with every returned cursor wakes after ``cursor``."""

    async def quiet(_elapsed: float, _cap: float) -> None:
        return None

    wakes = 0
    while True:
        cursor, change = await ledger.wait_for_item("orchestrator", cursor, 0, quiet)
        if change is None:
            return wakes
        wakes += 1


async def test_a_waiting_client_wakes_at_most_twice_through_the_first_walk(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await rig.poller.poll(client)
        assert paged_github.requested == [1, 2, 3]
        opened = await rig.ledger.read_next("orchestrator", 0, 1000)
        # A duplicate item for each open pull request but the first, and a refusal for each.
        assert len(opened[1]) == 2 * OPEN - 1
        assert await wakes_after(rig.ledger, start) <= 2
    finally:
        await close_rig(rig)


async def github_summary(ledger: Ledger) -> dict[str, Any]:
    """The ``github`` block ``snapshot()`` renders."""
    board, github, _counts, claims, freeze, error = await ledger.snapshot_observation(
        "orchestrator"
    )
    rendered = render_snapshot(
        "demo",
        board[0],
        board[1],
        board[2],
        1_000_000,
        github=github,
        github_error=error,
        claim_count=claims,
        freeze_reason=freeze,
    )
    summary: dict[str, Any] = rendered["github"]
    return summary


async def projected(ledger: Ledger, numbers: range) -> int:
    return sum([await ledger.pull_request(REPO, number) is not None for number in numbers])


async def walk_to(rig: Rig, paged: PagedGitHub, page: int) -> asyncio.Task[bool]:
    """Start a poll that stops inside the request for ``page``."""
    paged.hold_page = page
    paged.held.clear()
    paged.release.clear()
    client = httpx.AsyncClient(trust_env=False)

    async def poll() -> bool:
        async with client:
            return await rig.poller.poll(client)

    task = asyncio.create_task(poll())
    assert await asyncio.to_thread(paged.held.wait, HANG_GUARD)
    return task


async def test_progress_shows_while_the_first_walk_runs_and_not_after(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        polling = await walk_to(rig, paged_github, 3)
        summary = await github_summary(rig.ledger)
        assert summary["backfill"] == {"pages_done": 2, "pages_total": 3, "pulls_seen": 200}
        assert summary["as_of"] is None
        assert summary["as_of_is"] == GITHUB_AS_OF_IS
        # Every page read so far is projected, with its own as_of, and the cursor waits.
        assert await projected(rig.ledger, range(1, 201)) == 200
        assert await projected(rig.ledger, range(201, TOTAL + 1)) == 0
        pull = await rig.ledger.pull_request(REPO, 1)
        assert pull is not None
        assert pull.as_of == format_time(rig.clock.now())
        assert await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS) is None
        # No next item exists yet, so no client has woken.
        assert await rig.ledger.read_next("orchestrator", 0, 10) == (start + 200, [])
        assert await wakes_after(rig.ledger, start) == 0

        paged_github.release.set()
        assert await polling
        summary = await github_summary(rig.ledger)
        assert "backfill" not in summary
        assert summary["as_of"] == format_time(rig.clock.now())
        assert await projected(rig.ledger, range(1, TOTAL + 1)) == TOTAL
        # One change row per role in the batch (orchestrator and worker:fixture).
        assert await wakes_after(rig.ledger, start) == 2
    finally:
        paged_github.release.set()
        await close_rig(rig)


async def test_total_pages_is_null_without_a_last_link(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    paged_github.send_last = False
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        polling = await walk_to(rig, paged_github, 3)
        summary = await github_summary(rig.ledger)
        assert summary["backfill"] == {"pages_done": 2, "pages_total": None, "pulls_seen": 200}
        paged_github.release.set()
        assert await polling
    finally:
        paged_github.release.set()
        await close_rig(rig)


async def test_a_later_full_walk_commits_pages_and_advances_the_cursor_at_the_floor(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    # Three seconds apart, rows below the incremental floor (five minutes behind the newest)
    # begin on page 2.
    paged_github.rows = [row(number, spacing=3) for number in range(1, TOTAL + 1)]
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await rig.poller.poll(client)
        first = await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert first is not None
        # The next poll is the sixtieth, a full reconciliation.
        await rig.ledger.run(
            "system",
            lambda uow: uow.save_fetch_cursor(
                REPO, PULL_REQUESTS, replace(first, generation=RECONCILE_EVERY)
            ),
        )
        newest = row(1001, spacing=-10)
        paged_github.rows = [newest, *paged_github.rows]
        rig.clock.advance(30)
        before = await rig.ledger.head_seq()
        polling = await walk_to(rig, paged_github, 3)
        cursor = await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert cursor is not None
        assert cursor.as_of == format_time(rig.clock.now()) != first.as_of
        assert cursor.watermark == newest["updated_at"]
        assert cursor.generation == RECONCILE_EVERY  # a crash now repeats the full walk
        summary = await github_summary(rig.ledger)
        assert summary["backfill"]["pages_done"] == 2
        assert summary["as_of"] == cursor.as_of
        # Items are not deferred: the new pull request's duplicate item woke a client already.
        assert await wakes_after(rig.ledger, before) >= 1
        paged_github.release.set()
        assert await polling
        done = await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert done is not None
        assert done.generation == RECONCILE_EVERY + 1
        assert "backfill" not in await github_summary(rig.ledger)
    finally:
        paged_github.release.set()
        await close_rig(rig)


async def test_a_provider_error_on_page_two_keeps_page_one_and_clears_progress(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        paged_github.fail_page = 2
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await rig.poller.poll(client)
            assert rig.ledger.github_error == "GitHub pull request poll returned HTTP 500"
            assert await projected(rig.ledger, range(1, 101)) == 100
            assert await projected(rig.ledger, range(101, TOTAL + 1)) == 0
            assert await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS) is None
            summary = await github_summary(rig.ledger)
            assert "backfill" not in summary
            assert summary["error"] == rig.ledger.github_error
            events = len(await rig.ledger.events_after(0, 1000))
            paged_github.fail_page = None
            assert await rig.poller.poll(client)
        uids = [
            e.upstream_id for e in await rig.ledger.events_after(0, 1000) if e.source == "github"
        ]
        assert len(uids) == len(set(uids)) == TOTAL
        assert events < len(await rig.ledger.events_after(0, 1000))
        assert "error" not in await github_summary(rig.ledger)
    finally:
        await close_rig(rig)


async def test_a_provider_error_mid_walk_wakes_nobody_and_recovery_wakes_at_most_twice(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        paged_github.fail_page = 2
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await rig.poller.poll(client)
            assert rig.ledger.github_error is not None
            # Page 1 is projected but its merge refresh waits for the walk to finish.
            assert await projected(rig.ledger, range(1, 101)) == 100
            paged_github.fail_page = None
            assert await rig.poller.poll(client)
        assert await wakes_after(rig.ledger, start) <= 2
    finally:
        await close_rig(rig)


@pytest.mark.parametrize(
    ("status", "headers", "error"),
    [
        (500, {}, "GitHub pull request poll returned HTTP 500"),
        (429, {"Retry-After": "30"}, "GitHub rate limit reached"),
    ],
)
async def test_a_failed_first_walk_keeps_the_board_deferred_until_the_retry_completes(
    tmp_path: Path,
    paged_github: PagedGitHub,
    status: int,
    headers: dict[str, str],
    error: str,
) -> None:
    # The flag that defers reconciliation stays set after a failure: the board is half projected
    # for the whole retry delay, and only a completed walk (the cursor) ends it.
    paged_github.fail_page = 3
    paged_github.fail_status = status
    paged_github.fail_headers = headers
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await rig.poller.poll(client)
            assert rig.ledger.github_error == error
            assert await projected(rig.ledger, range(1, 201)) == 200
            assert await rig.ledger.fetch_cursor(REPO, PULL_REQUESTS) is None
            assert "backfill" not in await github_summary(rig.ledger)

            async def tick(uow: UnitOfWork) -> None:
                await uow.append(NewEvent("core", "core.tick", "during-the-delay"))
                uow.all_merge_pulls = True  # as the runtime's tick does

            await rig.ledger.run("system", tick)
            await rig.ledger.execute("orchestrator", "freeze", "freeze-1", {"reason": "delay"})
            if status == 429:
                requests = len(paged_github.requested)
                assert not await rig.poller.poll(client)  # still cooling down
                assert len(paged_github.requested) == requests
                await rig.ledger.run("system", tick)
            assert await wakes_after(rig.ledger, start) == 0
            assert (await rig.ledger.read_next("orchestrator", 0, 10))[1] == []

            paged_github.fail_page = None
            rig.clock.advance(31)
            assert await rig.poller.poll(client)
        assert await wakes_after(rig.ledger, start) == 2
        opened = (await rig.ledger.read_next("orchestrator", 0, 10_000))[1]
        assert len(opened) == 2 * OPEN - 1
        verdicts = [e for e in await rig.ledger.events_after(0, 10_000) if e.kind == MERGE_VERDICT]
        assert len(verdicts) == OPEN  # one per open pull request: reconciled once
    finally:
        await close_rig(rig)


async def test_a_worker_waiter_wakes_for_its_item_after_the_first_walk(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await rig.poller.poll(client)
        items = (await rig.ledger.read_next("orchestrator", 0, 1000))[1]
        assert {item.role for item in items} == {"orchestrator", "worker:fixture"}

        async def quiet(_elapsed: float, _cap: float) -> None:
            return None

        # The role-filtered waiter needs a row of its own, whichever role's item came last.
        cursor, change = await rig.ledger.wait_for_item("worker:fixture", start, 0, quiet)
        assert change is not None
        assert change["role"] == "worker:fixture"
        assert cursor > start
    finally:
        await close_rig(rig)


async def state_of(ledger: Ledger) -> dict[str, Any]:
    """Everything an interrupted walk must reproduce, except the times it was read."""
    events = await ledger.events_after(0, 10_000)
    items = (await ledger.read_next("orchestrator", 0, 10_000))[1]
    pulls = [await ledger.pull_request(REPO, number) for number in range(1, TOTAL + 1)]
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert cursor is not None
    return {
        "events": [(e.seq, e.source, e.kind, e.upstream_id) for e in events],
        "items": [(i.id, i.kind, i.subject_ref, i.role, i.rank_class, i.context) for i in items],
        "pulls": [replace(pull, as_of="") for pull in pulls if pull is not None],
        "cursor": (cursor.watermark, cursor.generation),
    }


async def test_a_restart_mid_walk_ends_where_an_uninterrupted_walk_does(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    control = await open_rig(tmp_path / "control", paged_github.url)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await control.poller.poll(client)
        expected = await state_of(control.ledger)
    finally:
        await close_rig(control)

    crashed = await open_rig(tmp_path / "crashed", paged_github.url)
    polling = await walk_to(crashed, paged_github, 3)
    polling.cancel()  # the process stops with two pages committed
    with pytest.raises(asyncio.CancelledError):
        await polling
    paged_github.release.set()
    stale = await crashed.ledger.fetch_cursor(REPO, PULL_BACKFILL)
    assert stale is not None
    assert await crashed.ledger.fetch_cursor(REPO, PULL_REQUESTS) is None
    await close_rig(crashed)

    paged_github.hold_page = None
    paged_github.requested.clear()
    restarted = await open_rig(tmp_path / "crashed", paged_github.url, lane=False)
    try:
        # The first poll of a new poller clears the dead walk's marker before anything else,
        # even when a cooldown stops that poll from walking.
        until = format_time(restarted.clock.now() + timedelta(seconds=30))
        await restarted.ledger.run(
            "system",
            lambda uow: uow.save_fetch_retry(REPO, PULL_REQUESTS, FetchRetry(until, 60)),
        )
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await restarted.poller.poll(client)
            assert "backfill" not in await github_summary(restarted.ledger)
            assert paged_github.requested == []
            restarted.clock.advance(31)
            assert await restarted.poller.poll(client)
        assert paged_github.requested == [1, 2, 3]  # from page 1
        assert await state_of(restarted.ledger) == expected
        uids = [e.upstream_id for e in await restarted.ledger.events_after(0, 10_000)]
        assert len(uids) == len(set(uids))
        assert "backfill" not in await github_summary(restarted.ledger)
    finally:
        await close_rig(restarted)


async def test_the_first_poll_after_a_restart_reconciles_every_row_and_later_polls_do_not(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    # Three seconds apart, so the oldest rows lie far below an incremental poll's floor.
    paged_github.rows = [row(number, spacing=3) for number in range(1, TOTAL + 1)]
    oldest_open = TOTAL - 1  # on page 3, and never touched by an incremental poll
    first = await open_rig(tmp_path, paged_github.url)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await first.poller.poll(client)
        before = await first.ledger.pull_request(REPO, oldest_open)
        assert before is not None
        cursor = await first.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert cursor is not None
        assert cursor.generation % RECONCILE_EVERY != 0
    finally:
        await close_rig(first)

    paged_github.requested.clear()
    restarted = await open_rig(tmp_path, paged_github.url, lane=False)
    try:
        restarted.clock.advance(3600)  # the downtime
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await restarted.poller.poll(client)
            assert paged_github.requested == [1, 2, 3]
            row_after = await restarted.ledger.pull_request(REPO, oldest_open)
            assert row_after is not None
            # The gate's verdict: the row from before the restart is stale at this time, the
            # row the restart's own walk wrote is not.
            policy = GatePolicy(
                max_age=timedelta(seconds=2), pull_max_age=timedelta(seconds=62), min_checks=1
            )
            cursor = await restarted.ledger.fetch_cursor(REPO, PULL_REQUESTS)
            now = restarted.clock.now()
            stale = _projection_reason(GateSnapshot(before, None, cursor), policy, now)
            assert stale is not None
            assert stale.code == "pr_stale"
            assert _projection_reason(GateSnapshot(row_after, None, cursor), policy, now) is None
            # The row is as fresh as the restart's own poll, not as old as the downtime.
            assert row_after.as_of == format_time(restarted.clock.now()) != before.as_of
            paged_github.requested.clear()
            restarted.clock.advance(1)
            assert await restarted.poller.poll(client)
            assert 3 not in paged_github.requested  # incremental again: the floor stops it
    finally:
        await close_rig(restarted)


async def test_a_restart_whose_first_walk_fails_walks_again_on_the_next_poll(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    first = await open_rig(tmp_path, paged_github.url)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await first.poller.poll(client)
    finally:
        await close_rig(first)

    paged_github.requested.clear()
    paged_github.fail_page = 2
    restarted = await open_rig(tmp_path, paged_github.url, lane=False)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await restarted.poller.poll(client)
            paged_github.fail_page = None
            paged_github.requested.clear()
            restarted.clock.advance(1)
            assert await restarted.poller.poll(client)
            assert paged_github.requested == [1, 2, 3]  # still owed a full walk
    finally:
        await close_rig(restarted)


async def test_a_tick_and_a_merge_command_between_pages_wake_nobody(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        start = await rig.ledger.head_seq()
        polling = await walk_to(rig, paged_github, 3)

        async def tick(uow: UnitOfWork) -> None:
            await uow.append(NewEvent("core", "core.tick", "between-pages"))
            uow.all_merge_pulls = True  # as the runtime's tick does

        await rig.ledger.run("system", tick)
        await rig.ledger.execute("orchestrator", "freeze", "freeze-1", {"reason": "between pages"})
        assert await projected(rig.ledger, range(1, 201)) == 200
        assert await wakes_after(rig.ledger, start) == 0
        assert (await rig.ledger.read_next("orchestrator", 0, 10))[1] == []

        paged_github.release.set()
        assert await polling
        assert await wakes_after(rig.ledger, start) == 2
        opened = await rig.ledger.read_next("orchestrator", 0, 10_000)
        assert len(opened[1]) == 2 * OPEN - 1
    finally:
        paged_github.release.set()
        await close_rig(rig)


async def test_a_claim_write_during_the_first_walk_reconciles_claim_pairs_only(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        await rig.ledger.execute(
            "orchestrator",
            "lane_start",
            "start-other",
            {"lane": "other", "worker": "other", "branch": "other-branch", "work_items": []},
        )

        async def kinds() -> list[str]:
            return [i.kind for i in (await rig.ledger.read_next("orchestrator", 0, 10_000))[1]]

        polling = await walk_to(rig, paged_github, 3)
        head = f"{1:040x}"  # pull request 1 is on the shared branch, which lane `lane` owns
        resource = GitHubResource(
            (
                GitHubRecord(
                    "src/x.py",
                    "pull_file",
                    {"number": 1, "head_sha": head, "path": "src/x.py", "status": "modified"},
                ),
            ),
            attributes={"head_sha": head},
        )
        await rig.ledger.run(
            "system",
            lambda uow: apply_resource(uow, REPO, FILES, "1", resource, format_time(BASE)),
        )
        for lane, worker in (("lane", "fixture"), ("other", "other")):
            await rig.ledger.execute(
                f"worker:{worker}",
                "claim",
                f"claim-{lane}",
                {"lane": lane, "globs": ["src/**"], "reason": "test"},
            )
        # The two lanes' claims collide, and that is reconciled now; the pull request pass waits.
        assert CLAIM_OVERLAP in await kinds()
        assert PR_CLAIM_OVERLAP not in await kinds()

        paged_github.release.set()
        assert await polling
        assert PR_CLAIM_OVERLAP in await kinds()
    finally:
        paged_github.release.set()
        await close_rig(rig)


async def test_a_merge_seen_on_a_deferred_page_is_still_observed(
    tmp_path: Path, paged_github: PagedGitHub
) -> None:
    rig = await open_rig(tmp_path, paged_github.url)
    try:
        polling = await walk_to(rig, paged_github, 3)
        polling.cancel()  # a partial first walk: pages one and two are projected
        with pytest.raises(asyncio.CancelledError):
            await polling
        paged_github.release.set()
        before = await rig.ledger.pull_request(REPO, 2)
        assert before is not None
        assert before.state == "open"

        merged = {
            **row(2),
            "state": "closed",
            "merged_at": format_time(BASE + timedelta(seconds=5)),
            "updated_at": format_time(BASE + timedelta(seconds=5)),
            "merge_commit_sha": "e" * 40,
        }
        paged_github.rows = [merged, *(r for r in paged_github.rows if r["number"] != 2)]
        # The retry is a first walk again (no cursor). Hold its last page: pages one and two
        # are deferred, and the transition on page one must still be recorded.
        polling = await walk_to(rig, paged_github, 3)
        kinds = [e.kind for e in await rig.ledger.events_after(0, 10_000)]
        assert kinds.count(MERGE_OBSERVED) == 1
        outside = [i for i in (await rig.ledger.read_next("orchestrator", 0, 10))[1]]
        # The PR's lane has no delivery route, so the orchestrator is also asked to tell it.
        assert sorted((i.kind, i.subject_ref.split("@")[0]) for i in outside) == [
            (LANE_MERGE_UNROUTED, f"{REPO}#2"),
        ]
        # The merge went outside the gate: it waits to be judged by its checks.
        waiting = await rig.ledger.fetch_cursor(REPO, PENDING_REVIEWS)
        assert pending_numbers(waiting) == {2}
        paged_github.release.set()
        assert await polling
    finally:
        paged_github.release.set()
        await close_rig(rig)


def test_the_gate_verdict_names_what_its_as_of_measures() -> None:
    verdict = evaluate_gate(GateSnapshot(None, None), GatePolicy(), BASE)
    rendered = asdict(verdict)
    assert rendered["as_of_is"] == GATE_AS_OF_IS
    assert "oldest" in rendered["as_of_is"]
