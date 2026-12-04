"""The poller keeps a floor under the shared per-user GitHub rate limit (ticket 12)."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters import github as github_module
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github import details as details_module
from plotroom.adapters.github.budget import RateBudget, RateFloor
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import ConfigError, load_config
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_READY
from plotroom.core.merge_gate import GatePolicy
from test_github_details import API, REPO, Fixture

LIMIT = 5000
FLOOR = 1000
RESET_IN = 2400  # seconds from the clock's start to the limit's reset


class Stop(Exception):
    """Ends the poller's loop after the cycles a test wants."""


@dataclass
class Provider:
    """The detail fixture, with the rate-limit headers a real response carries."""

    fixture: Fixture
    clock: FixedClock
    remaining: int
    drop: int = 0  # what each request takes off the count, as other clients would
    paths: list[str] = field(default_factory=lambda: list[str]())

    def handle(self, request: httpx.Request) -> httpx.Response:
        try:
            response = self.fixture.handle(request)
        except AssertionError:  # a route the detail fixture does not serve
            response = httpx.Response(404)
        self.remaining -= self.drop
        self.paths.append(request.url.path.removeprefix(f"/repos/{REPO}"))
        graphql = request.url.path == "/graphql"
        response.headers.update(
            {
                "X-RateLimit-Limit": str(5000 if not graphql else 12500),
                "X-RateLimit-Remaining": str(self.remaining if not graphql else 12000),
                "X-RateLimit-Reset": str(int(self.clock.now().timestamp()) + RESET_IN),
                "X-RateLimit-Resource": "graphql" if graphql else "core",
            }
        )
        return response

    def asked(self, path: str) -> int:
        return self.paths.count(path)


@dataclass
class Rig:
    ledger: Ledger
    clock: FixedClock
    provider: Provider
    budget: RateBudget
    poller: GitHubPoller
    details: GitHubDetailPoller
    client: httpx.AsyncClient


@asynccontextmanager
async def rig(
    directory: Path, remaining: int, floor: RateFloor | None = None
) -> AsyncGenerator[Rig]:
    clock = FixedClock()
    provider = Provider(Fixture(), clock, remaining)
    budget = RateBudget(clock, floor or RateFloor(count=FLOOR))
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    store = SqliteStore("fixture", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=GatePolicy(1),
        live_merge_controller=False,
    )
    ledger.start()
    await ledger.set_github_error(None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handle)) as client:
        try:
            yield Rig(
                ledger,
                clock,
                provider,
                budget,
                GitHubPoller(
                    ledger,
                    clock,
                    REPO,
                    credential,
                    PullRequestFetcher(API, REPO, budget),
                    60,
                    budget,
                ),
                GitHubDetailPoller(
                    ledger,
                    clock,
                    GitHubReadClient(API, REPO, budget),
                    credential,
                    ("image",),
                    include_issue_tree=True,
                ),
                client,
            )
        finally:
            await ledger.stop()
            await store.close()


async def run_cycles(
    monkeypatch: pytest.MonkeyPatch,
    rig: Rig,
    cycles: int,
    between: Callable[[int, float], Awaitable[None]],
) -> None:
    """Run the poller's real loop for ``cycles`` cycles; ``between`` sees each sleep."""
    sleeps = 0

    async def sleep(seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        await between(sleeps, seconds)
        if sleeps >= cycles:
            raise Stop

    @asynccontextmanager
    async def client(*_: Any, **__: Any) -> AsyncGenerator[httpx.AsyncClient]:
        yield rig.client

    monkeypatch.setattr(github_module, "_sleep", sleep)
    monkeypatch.setattr(github_module, "repository_client", client)
    with pytest.raises(Stop):
        await rig.poller.run(rig.details.poll)


async def nothing(*_: object) -> None:
    return None


async def open_verdict(rig: Rig) -> None:
    await rig.ledger.run(
        "system",
        lambda uow: uow.raise_item(
            MERGE_READY, "4", "clerk", {"repository": REPO, "head_sha": "1" * 40}
        ),
    )


async def test_the_poller_stops_at_the_floor_and_sleeps_until_the_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    async with rig(tmp_path, 4000) as r:
        asked: list[int] = []
        delays: list[float] = []

        async def between(cycle: int, seconds: float) -> None:
            asked.append(len(r.provider.paths))
            delays.append(seconds)
            if cycle == 1:
                r.provider.remaining = FLOOR - 100  # another client spent the rest of the hour

        await run_cycles(monkeypatch, r, 3, between)

        # Cycle 2 read the low count and crossed the floor; cycle 3 made no request at all.
        assert asked[2] == asked[1] > asked[0] > 0
        # It sleeps until the limit resets instead of its poll interval.
        assert delays[2] == pytest.approx(RESET_IN + 1, abs=2)
        # A hold is not an outage: the gate sees stale evidence, never an unavailable GitHub.
        assert r.ledger.github_error is None
        holds = [m for m in caplog.messages if "holding polling until" in m]
        assert len(holds) == 1
        assert "2026-" in holds[0]


async def test_each_cycle_logs_its_requests_and_the_last_remaining_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    async with rig(tmp_path, 4321) as r:
        await run_cycles(monkeypatch, r, 1, nothing)
        spend = [m for m in caplog.messages if "poll cycle made" in m]
        assert len(spend) == 1
        made = r.provider.paths
        assert f"made {len(made)} requests" in spend[0]
        assert "4321 of 5000" in spend[0]


async def test_between_the_lines_only_optional_reads_wait(tmp_path: Path) -> None:
    async with rig(tmp_path, 1500) as r:  # under twice the floor, over the floor
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        await r.details.poll(r.client)
        assert r.provider.asked("/issues")
        assert r.provider.asked("/pulls/4")
        assert r.provider.asked("/deployments") == 0
    async with rig(tmp_path / "plenty", 4000) as plenty:
        await plenty.poller.poll(plenty.client)
        await plenty.details.poll(plenty.client)
        await plenty.details.poll(plenty.client)
        assert plenty.provider.asked("/deployments")


async def test_a_hold_reads_only_for_an_open_merge_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await open_verdict(r)
        marks: list[int] = []
        optional = ("/issues", "/deployments", "/issues/comments", "/pulls/4/files")
        first: dict[str, int] = {}

        async def between(cycle: int, seconds: float) -> None:
            marks.append(len(r.provider.paths))
            if cycle == 1:  # the budget knew nothing until this cycle's responses came back
                first.update({path: r.provider.asked(path) for path in optional})

        await run_cycles(monkeypatch, r, 4, between)
        # The held cycles still read, but only what the gate needs for the verdict.
        assert marks[3] > marks[1] > marks[0]
        assert r.provider.asked("/issues/4/labels") > 1  # the verdict's own evidence
        assert r.provider.asked("/graphql") > 2  # and its review threads
        for path in optional:
            assert r.provider.asked(path) == first[path], path


async def test_a_hold_gives_up_the_last_quarter_of_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR // 4 - 1) as r:
        await open_verdict(r)
        marks: list[int] = []

        async def between(cycle: int, seconds: float) -> None:
            marks.append(len(r.provider.paths))
            await open_verdict(r)

        await run_cycles(monkeypatch, r, 3, between)
        assert marks[2] == marks[1]  # nothing is spent below the reserve, verdict or not


async def test_only_the_gate_reads_and_the_ticket_tree_pass_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await run_cycles(monkeypatch, r, 1, nothing)
        assert await r.details.cooling_down()  # optional work waits for the reset
        assert not await r.details.cooling_down(essential=True)  # the gate's and the tree's reads


async def test_the_cycle_that_crosses_the_floor_is_already_reduced(tmp_path: Path) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        r.provider.remaining = FLOOR - 100
        await r.details.poll(r.client)  # the first reads show the crossing
        before = r.provider.asked("/issues")
        await r.details.poll(r.client)
        assert r.provider.asked("/issues") == before  # no verdict is open: nothing more is read


async def test_a_restart_during_a_hold_serves_the_saved_state_not_an_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await run_cycles(monkeypatch, r, 2, nothing)
        asked = len(r.provider.paths)
        # A new process has the ledger's initial state: no poll has finished yet.
        await r.ledger.set_github_error("waiting for the first GitHub poll")
        assert not await r.poller.poll(r.client)
        assert r.ledger.github_error is None  # stale, not unavailable
        assert len(r.provider.paths) == asked


async def test_turning_the_floor_off_frees_a_saved_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await run_cycles(monkeypatch, r, 2, nothing)
        asked = len(r.provider.paths)
        assert not await r.poller.poll(r.client)  # held
        assert len(r.provider.paths) == asked
        r.budget.floor = RateFloor(count=0)  # the owner set rate_floor = 0 and restarted
        await r.poller.poll(r.client)
        assert len(r.provider.paths) > asked


def use_the_rig_client(monkeypatch: pytest.MonkeyPatch, r: Rig) -> None:
    """Make the on-demand reads go through the rig's transport, not the network."""

    @asynccontextmanager
    async def client(*_: Any, **__: Any) -> AsyncGenerator[httpx.AsyncClient]:
        yield r.client

    monkeypatch.setattr(details_module, "repository_client", client)


async def test_a_head_mismatch_note_does_not_spend_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        use_the_rig_client(monkeypatch, r)
        elapsed = [1000.0]  # the lookup's own cache clock
        monkeypatch.setattr(details_module, "monotonic", lambda: elapsed[0])
        await run_cycles(monkeypatch, r, 2, nothing)
        asked = len(r.provider.paths)
        assert await r.details.read_open_pull(4, "2" * 40) is None
        assert len(r.provider.paths) == asked  # waits under the floor, as the docs say
        r.clock.advance(RESET_IN + 5)  # a fresh hour, and the cache entry has aged out:
        elapsed[0] += details_module.PULL_HEAD_CACHE_SECONDS + 1
        r.provider.remaining = 5000
        # the very lookup that waited reads now
        read = await r.details.read_open_pull(4, "2" * 40)
        assert read is not None
        assert read.head_sha == "1" * 40
        assert len(r.provider.paths) == asked + 1


async def test_the_gate_confirm_reads_down_to_the_reserve_then_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        use_the_rig_client(monkeypatch, r)
        await r.poller.poll(r.client)
        assert r.budget.holding()
        r.details.ci_workflow = "ci"
        snapshot = await r.ledger._store.read_merge_gate(REPO, 4)  # pyright: ignore[reportPrivateUsage]
        # Exactly the reserve is still allowed: it gets past the gate to the evidence reads
        # (the detail fixture serves no CI workflow, so the confirmation itself comes back empty).
        r.provider.remaining = r.budget.remaining = FLOOR // 4
        asked = len(r.provider.paths)
        await r.details.confirm_gate(snapshot)
        assert "/actions/workflows/ci/runs" in r.provider.paths[asked:]
        # One request below it, the gate fails closed and nothing more is spent.
        r.provider.remaining = r.budget.remaining = FLOOR // 4 - 1
        asked = len(r.provider.paths)
        assert await r.details.confirm_gate(snapshot) is None
        assert len(r.provider.paths) == asked


async def test_the_hold_ends_at_the_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        marks: list[int] = []

        async def between(cycle: int, seconds: float) -> None:
            marks.append(len(r.provider.paths))
            if cycle == 3:
                r.clock.advance(RESET_IN + 5)
                r.provider.remaining = 5000

        await run_cycles(monkeypatch, r, 4, between)
        assert marks[2] == marks[1]
        assert marks[3] > marks[2]  # the cycle after the reset is an ordinary one


async def test_the_board_says_how_old_its_reading_is_and_the_gate_refuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await run_cycles(monkeypatch, r, 2, nothing)
        r.clock.advance(600)  # much longer than the evidence window
        _, github, _, _, _ = await r.ledger.snapshot_summary("orchestrator")
        assert github is not None
        assert github.age_seconds == 600 + 0
        assert github.holding_until is not None
        verdict = await r.ledger.merge_gate("orchestrator", 4)
        assert verdict.verdict == "REFUSE"
        assert {reason.code for reason in verdict.reasons} & {
            "pr_stale",
            "stale_ci",
            "stale_threads",
        }
        assert "pr_unavailable" not in {reason.code for reason in verdict.reasons}


def test_graphql_responses_do_not_move_the_core_count() -> None:
    budget = RateBudget(FixedClock(), RateFloor(count=FLOOR))
    reset = str(int(FixedClock().now().timestamp()) + 60)
    headers = {"X-RateLimit-Reset": reset}
    budget.observe(
        httpx.Response(
            200,
            headers={**headers, "X-RateLimit-Remaining": "900", "X-RateLimit-Limit": "5000"},
        )
    )
    budget.observe(
        httpx.Response(
            200,
            headers={
                **headers,
                "X-RateLimit-Remaining": "12000",
                "X-RateLimit-Resource": "graphql",
            },
        )
    )
    assert (budget.remaining, budget.requests, budget.holding()) == (900, 2, True)
    assert budget.take_spend() == {"cycle": 2}
    assert budget.requests == 0


def test_a_share_of_the_limit_needs_a_limit_and_zero_turns_the_floor_off() -> None:
    clock = FixedClock()
    reset = str(int(clock.now().timestamp()) + 60)
    low = {"X-RateLimit-Remaining": "50", "X-RateLimit-Reset": reset}
    share = RateBudget(clock, RateFloor(share=0.2))
    share.observe(httpx.Response(200, headers=low))
    assert not share.holding()  # no limit seen yet, so no share to take
    share.observe(httpx.Response(200, headers={**low, "X-RateLimit-Limit": "5000"}))
    assert share.holding()
    off = RateBudget(clock, RateFloor(count=0))
    off.observe(httpx.Response(200, headers={**low, "X-RateLimit-Limit": "5000"}))
    assert not off.holding()
    assert off.optional_ok()


@pytest.mark.parametrize(
    ("setting", "floor"),
    [
        ("", RateFloor()),
        ("rate_floor = 1500", RateFloor(count=1500)),
        ("rate_floor = 0", RateFloor(count=0)),
        ('rate_floor = "30%"', RateFloor(share=0.3)),
    ],
)
def test_the_floor_is_configurable_per_project(
    tmp_path: Path, setting: str, floor: RateFloor
) -> None:
    config = load_config(write_config(tmp_path, setting), {})
    assert config.github["demo"].rate_floor == floor


@pytest.mark.parametrize("setting", ["rate_floor = -1", 'rate_floor = "all"', "rate_floor = true"])
def test_a_bad_floor_is_refused(tmp_path: Path, setting: str) -> None:
    with pytest.raises(ConfigError, match="rate_floor"):
        load_config(write_config(tmp_path, setting), {})


def write_config(directory: Path, setting: str) -> Path:
    path = directory / "plotroom.toml"
    path.write_text(
        f"""
[projects.demo.github]
repository = "example/repo"
{setting}
"""
    )
    return path


async def test_a_cold_start_stops_at_the_floor_and_resumes_after_the_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path / "unlimited", 5000, RateFloor(count=0)) as free:
        await run_cycles(monkeypatch, free, 1, nothing)
        full = len(free.provider.paths)  # what a start-up pass costs with no floor
    async with rig(tmp_path / "limited", FLOOR + 6) as r:
        r.provider.drop = 3  # the start-up walk shares the hour with other clients
        marks: list[int] = []
        delays: list[float] = []

        async def between(cycle: int, seconds: float) -> None:
            marks.append(len(r.provider.paths))
            delays.append(seconds)
            if cycle == 3:  # the reset: a fresh hour, and the walk begins again
                r.clock.advance(RESET_IN + 5)
                r.provider.remaining = 5000
                r.provider.drop = 0

        await run_cycles(monkeypatch, r, 4, between)
        # The first pass stops short of what an unlimited start-up reads, and the held cycle
        # after it reads nothing at all.
        assert marks[0] <= full // 2
        assert marks[2] == marks[1] == marks[0]
        assert delays[2] == pytest.approx(RESET_IN + 1, abs=2)
        # After the reset the start-up completes.
        assert marks[3] - marks[2] >= full - marks[0]
        assert r.provider.asked("/pulls/4/files")


async def test_a_long_first_walk_stops_between_pages_at_the_floor(tmp_path: Path) -> None:
    clock = FixedClock()
    reset = str(int(clock.now().timestamp()) + RESET_IN)
    pages: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages.append(page)
        row = {
            "number": page,
            "state": "open",
            "merged_at": None,
            "updated_at": "2026-11-22T12:00:00Z",
            "head": {"ref": f"b{page}", "sha": "1" * 40, "repo": {"full_name": REPO}},
            "body": "",
        }
        headers = {
            "X-RateLimit-Limit": "5000",
            "X-RateLimit-Remaining": str(FLOOR + 5 - 3 * page),
            "X-RateLimit-Reset": reset,
            "Link": f'<{API}/repositories/1/pulls?page={page + 1}>; rel="next"',
        }
        return httpx.Response(200, json=[row], headers=headers)

    async with rig(tmp_path, 5000) as r:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            assert not await r.poller.poll(client)
        assert len(pages) < 4  # the list has no end; the floor does
        assert r.ledger.github_error is None
        await r.poller._note_spend()  # pyright: ignore[reportPrivateUsage]
        saved = await r.ledger.fetch_retry(REPO, "rate_floor")
        assert saved is not None
        assert saved.until > format_time(r.clock.now())


async def test_the_spend_log_tells_scheduled_and_on_demand_reads_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    async with rig(tmp_path, 4000) as r:

        @asynccontextmanager
        async def client(*_: Any, **__: Any) -> AsyncGenerator[httpx.AsyncClient]:
            yield r.client

        monkeypatch.setattr(details_module, "repository_client", client)
        read = await r.details.read_open_pull(4, "2" * 40)
        assert read is not None
        assert read.head_sha == "1" * 40
        await run_cycles(monkeypatch, r, 1, nothing)
        line = next(m for m in caplog.messages if "poll cycle made" in m)
        assert "on demand since the last cycle: read_pull_head 1" in line
        assert f"made {len(r.provider.paths) - 1} requests" in line


async def test_essential_reads_go_on_below_the_floor_and_stop_at_the_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR - 100) as r:
        await run_cycles(monkeypatch, r, 1, nothing)
        assert await r.details.cooling_down()  # diagnostics and optional work wait
        assert not await r.details.cooling_down(essential=True)  # the gate's confirm does not
        r.provider.remaining = FLOOR // 4 - 1
        await r.poller.poll(r.client)  # not held for want of a verdict; read nothing
        r.budget.remaining = FLOOR // 4 - 1
        assert await r.details.cooling_down(essential=True)  # the reserve is the end
