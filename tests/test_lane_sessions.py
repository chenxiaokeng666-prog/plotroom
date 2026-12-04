"""Lane sessions that share one worker token, through real ``plotroom connect --stdio`` processes.

Each session is told apart by the git worktree it works in, whether its proxy started in that
worktree, inherited its location from the client, or was told its location by the client.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from gitrepo import add_worktree, git, make_repository
from patience import hang_guard
from plotroom.adapters.mcp.server import build_app
from plotroom.app.tokens import TokenRegistry
from plotroom.core.ledger import Ledger
from plotroom.core.worker_ci import WORKER_CI_REFUSAL
from rawproxy import RawProxy, modern_call, spawn_proxy
from slow_server import serving_app
from test_lane_binding import HEAD_A, HEAD_B, open_ledger, seed, seed_pulls, stored, two_lanes
from test_worker_ci import lane

pytestmark = pytest.mark.usefixtures("token_home")

# A client: it stays alive as the parent of the command it runs in the given directory.
_CLIENT = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[2:], cwd=sys.argv[1]))"


def client(runs_in: Path) -> tuple[str, ...]:
    return (sys.executable, "-c", _CLIENT, str(runs_in))


def uv() -> tuple[str, ...]:
    found = shutil.which("uv")
    if found is None:
        pytest.skip("uv is not installed")
    return (
        found,
        "run",
        "--no-project",
        "--offline",
        "--no-config",
        "--python",
        sys.executable,
        "--",
    )


@dataclass
class World:
    ledger: Ledger
    url: str
    agent: str
    solo: str
    main: Path
    a: Path  # a worktree beside the main checkout, on feature/a
    b: Path  # one inside it, on feature/b
    c: Path  # one on feature/c, detached to begin with
    plain: Path  # an ordinary checkout of another clone


@pytest.fixture
async def world(tmp_path: Path) -> AsyncGenerator[World]:
    main = make_repository(tmp_path / "repo")
    a = add_worktree(main, tmp_path / "lane-a", "feature/a")
    b = add_worktree(main, main / ".claude" / "worktrees" / "lane-b", "feature/b")
    c = add_worktree(main, tmp_path / "lane-c", "feature/c")
    git(c, "switch", "--quiet", "--detach")
    plain = make_repository(tmp_path / "plain")
    tokens = TokenRegistry(tmp_path / "data")
    agent = tokens.issue("fixture", "worker:agent", local=False).bearer
    solo = tokens.issue("fixture", "worker:solo", local=False).bearer
    (tmp_path / "ledger").mkdir()
    async with open_ledger(tmp_path / "ledger") as ledger:
        await seed(
            ledger,
            *two_lanes(),
            lane("c", "agent", "feature/c"),
            lane("s", "solo", "feature/s"),
        )
        await seed_pulls(ledger)
        app = build_app(
            ("fixture",),
            ("127.0.0.1:*",),
            ledgers={"fixture": ledger},
            authenticate=tokens.authenticate,
        )
        async with serving_app(app) as url:
            yield World(ledger, url, agent, solo, main, a, b, c, plain)


class Session:
    def __init__(self, proxy: RawProxy) -> None:
        self.proxy = proxy
        self._ids = count(1)

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        request_id = next(self._ids)
        self.proxy.send(modern_call(request_id, tool, arguments))
        reply = await self.proxy.answer(request_id)
        return json.loads(reply["result"]["content"][0]["text"])

    async def data(self, tool: str, **arguments: Any) -> Any:
        reply = await self.call(tool, **arguments)
        assert reply["ok"], reply
        return reply["data"]

    async def refusal(self, tool: str, **arguments: Any) -> str:
        reply = await self.call(tool, **arguments)
        assert not reply["ok"], reply
        assert reply["error"]["code"] == "forbidden", reply
        return reply["error"]["message"]

    async def select(self, directory: Path) -> None:
        assert (await self.data("session_worktree", directory=str(directory))) == {
            "directory": str(directory)
        }


async def session(
    world: World,
    cwd: Path,
    *,
    launcher: tuple[str, ...] = (),
    token: str | None = None,
    repository_root: Path | None = None,
) -> Session:
    env = {"PLOTROOM_TOKEN": token or world.agent}
    args = ("--repository-root", str(repository_root)) if repository_root is not None else ()
    return Session(
        await spawn_proxy("--url", world.url, *args, env=env, cwd=cwd, launcher=launcher)
    )


type Pulls = dict[str, tuple[int, int, str]]  # lane: its PR, a failed job of it, its head


async def work_own_lane(session: Session, own: str, pulls: Pulls) -> None:
    """The acceptance, first half: claim, lane_ready, pr_ci and ci_log on its own lane."""
    number, job, head = pulls[own]
    await session.data(
        "claim", lane=own, globs=[f"src/{own}/**"], reason="work", request_id=f"claim-{own}"
    )
    await session.data("lane_ready", lane=own, pr=number, head_sha=head, request_id=f"ready-{own}")
    assert (await session.data("pr_ci", pr=number))["head_sha"] == head
    assert (await session.data("ci_log", job=job))["lines"] == ["boom"]


async def refused_elsewhere(
    session: Session, world: World, own: str, other: str, pulls: Pulls
) -> None:
    """The second half: the sibling lane and the orchestrator's tools are refused and nothing is
    written. Run it while no other session writes, so the comparison sees these calls alone."""
    foreign_number, foreign_job, foreign_head = pulls[other]
    before = await stored(world.ledger, other), await world.ledger.head_seq()
    claim = {"lane": other, "globs": ["x"], "reason": "r", "request_id": f"x-{own}"}
    ready = {
        "lane": other,
        "pr": foreign_number,
        "head_sha": foreign_head,
        "request_id": f"y-{own}",
    }
    report = {"kind": "claude.turn_report", "session_id": own, "body": "r", "lane": other}
    refused: list[tuple[str, dict[str, Any]]] = [
        ("claim", claim),
        ("lane_ready", ready),
        ("ingest", report),
    ]
    for tool, arguments in refused:
        assert f"bound to lane '{own}'" in await session.refusal(tool, **arguments)
    assert (await session.refusal("pr_ci", pr=foreign_number)).startswith(WORKER_CI_REFUSAL)
    assert (await session.refusal("ci_log", job=foreign_job)).startswith(WORKER_CI_REFUSAL)
    start = {"lane": "n", "worker": "agent", "branch": "n", "work_items": list[str]()}
    orchestrator_only: list[tuple[str, dict[str, Any]]] = [
        ("lane_start", start),
        ("lane_archive", {"lane": own}),
        ("freeze", {"reason": "r"}),
    ]
    for tool, arguments in orchestrator_only:
        assert "may not execute" in await session.refusal(tool, **arguments, request_id="o")
    assert (await stored(world.ledger, other), await world.ledger.head_seq()) == before


PULLS = {"a": (5, 12, HEAD_A), "b": (6, 22, HEAD_B)}


async def test_two_sessions_with_one_token_each_work_their_own_lane(world: World) -> None:
    # Codex starts the proxy in the worktree. Another client works in its worktree and starts
    # the proxy, through uv, in the main checkout.
    codex = await session(world, world.a)
    claude = await session(world, world.b, launcher=(*client(world.main), *uv()))
    try:
        async with hang_guard():
            await asyncio.gather(
                work_own_lane(codex, "a", PULLS), work_own_lane(claude, "b", PULLS)
            )
            # One at a time: each compares the sibling lane and the ledger around its own calls.
            await refused_elsewhere(codex, world, "a", "b", PULLS)
            await refused_elsewhere(claude, world, "b", "a", PULLS)
    finally:
        await asyncio.gather(codex.proxy.close(), claude.proxy.close())


async def test_the_other_client_shapes_and_a_branch_switch(world: World) -> None:
    # As Claude Code's CLI was measured: client and proxy both in the worktree.
    direct = await session(world, world.a, launcher=client(world.a))
    through_uv = await session(world, world.a, launcher=(*client(world.a), *uv()))
    # A client in the main checkout, started by a process in a lane worktree.
    nested = await session(
        world, world.a, launcher=(*client(world.main), *client(world.main), *uv())
    )
    detached = await session(world, world.c)
    solo = await session(world, world.plain, token=world.solo)
    sessions = (direct, through_uv, nested, detached, solo)
    claim: dict[str, Any] = {"globs": ["docs/**"], "reason": "work"}
    try:
        async with hang_guard():
            for number, bound in enumerate((direct, through_uv)):
                await bound.data("claim", lane="a", request_id=f"d{number}", **claim)
                refused = await bound.refusal("claim", lane="b", request_id=f"e{number}", **claim)
                assert "bound to lane 'a' by its branch 'feature/a'" in refused

            refused = await nested.refusal("claim", lane="a", request_id="n", **claim)
            assert "main checkout only" in refused
            assert (await nested.data("snapshot"))["project"] == "fixture"

            refused = await detached.refusal("claim", lane="c", request_id="c1", **claim)
            assert "detached HEAD" in refused
            git(world.c, "switch", "--quiet", "feature/c")
            await detached.data("claim", lane="c", request_id="c2", **claim)

            # A lane worker with its own token in a plain checkout is as it was.
            await solo.data("claim", lane="s", request_id="s", **claim)
    finally:
        await asyncio.gather(*(entry.proxy.close() for entry in sessions))


async def test_a_desktop_proxy_selects_its_lane_without_changing_a_peer(world: World) -> None:
    desktop = await session(world, world.c)
    peer = await session(world, world.b)
    claim: dict[str, Any] = {"globs": ["docs/**"], "reason": "work"}
    try:
        async with hang_guard():
            assert "detached HEAD" in await desktop.refusal(
                "claim", lane="a", request_id="detached", **claim
            )
            await desktop.select(world.a)
            await work_own_lane(desktop, "a", PULLS)
            await work_own_lane(peer, "b", PULLS)

            git(world.a, "switch", "--quiet", "-c", "feature/switched")
            assert "no lane of this worker matches its branch 'feature/switched'" in (
                await desktop.refusal("claim", lane="a", request_id="switched", **claim)
            )
            await peer.data("claim", lane="b", request_id="peer-after-switch", **claim)
    finally:
        await asyncio.gather(desktop.proxy.close(), peer.proxy.close())


async def test_a_proxy_outside_the_repository_can_use_an_explicit_anchor(world: World) -> None:
    proxy = await session(world, world.plain, repository_root=world.main)
    try:
        async with hang_guard():
            await proxy.select(world.a)
            await work_own_lane(proxy, "a", PULLS)
    finally:
        await proxy.proxy.close()


async def test_a_bad_selection_replaces_the_previous_worktree(world: World, tmp_path: Path) -> None:
    git(world.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    foreign = add_worktree(world.plain, tmp_path / "foreign", "feature/a")
    default = add_worktree(world.main, tmp_path / "default", "trunk")
    unmatched = add_worktree(world.main, tmp_path / "unmatched", "feature/unmatched")
    other_worker = add_worktree(world.main, tmp_path / "other-worker", "feature/s")
    ambiguous = add_worktree(world.main, tmp_path / "ambiguous", "sprint/both")
    # Older ledgers could have overlapping patterns. lane_start now refuses those keys.
    await seed(
        world.ledger,
        lane("d", "agent", "x/d", branch_pattern="sprint/*"),
        lane("e", "agent", "x/e", branch_pattern="*/both"),
    )
    proxy = await session(world, world.a)
    non_repo = tmp_path / "non-repo"
    non_repo.mkdir()
    refusals = [
        (world.main, "main checkout only"),
        (non_repo, "not a git checkout"),
        (tmp_path / "missing", "unreadable"),
        (foreign, "unreadable"),
        (world.c, "detached HEAD"),
        (default, "'trunk' is the default branch"),
        (unmatched, "no lane of this worker matches its branch 'feature/unmatched'"),
        (other_worker, "no lane of this worker matches its branch 'feature/s'"),
        (ambiguous, "its branch 'sprint/both' matches lanes 'd' and 'e'"),
    ]
    try:
        async with hang_guard():
            number, _, head = PULLS["a"]
            for index, (directory, reason) in enumerate(refusals):
                await proxy.select(world.a)
                await proxy.data(
                    "claim",
                    lane="a",
                    globs=[f"valid/{index}/**"],
                    reason="work",
                    request_id=f"valid-{index}",
                )
                seq = await world.ledger.head_seq()
                await proxy.select(directory)
                assert reason in await proxy.refusal(
                    "claim",
                    lane="a",
                    globs=["invalid/**"],
                    reason="work",
                    request_id=f"invalid-{index}",
                )
                assert reason in await proxy.refusal(
                    "lane_ready", lane="a", pr=number, head_sha=head, request_id=f"ready-{index}"
                )
                assert await world.ledger.head_seq() == seq
    finally:
        await proxy.proxy.close()
