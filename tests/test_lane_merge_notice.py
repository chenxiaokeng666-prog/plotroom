"""A lane's worker is told once, by its configured channel, that the lane's PR merged."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import load_config
from plotroom.app.runtime import ProjectRuntime
from plotroom.core.actions import SWITCHBOARD_SEND, Action
from plotroom.core.catalog import build_catalog
from plotroom.core.github import PULL_REQUESTS, ObservedPull, apply_pull_poll
from plotroom.core.lane_merge_notice import LANE_MERGE_UNROUTED
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_OBSERVED
from plotroom.core.trigger_actions import DeliveryRoute

REPO = "sample/project"
STAMP = "2026-11-30T10:00:00.000000Z"
MERGE_SHA = "b" * 40
ROUTES = {
    "codex": DeliveryRoute("switchboard", "fixture-peer"),
    "claude": DeliveryRoute("claude", "fixture-session"),
}
WORKERS = frozenset({"codex", "claude", "unrouted"})


@asynccontextmanager
async def open_ledger(directory: Path, clock: FixedClock) -> AsyncGenerator[Ledger]:
    store = SqliteStore("demo", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(WORKERS, github_repository=REPO, delivery_routes=ROUTES),
        clock,
        github_repository=REPO,
        drain_enabled=True,
        live_merge_controller=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def start_lanes(ledger: Ledger) -> None:
    for worker in sorted(WORKERS):
        await ledger.execute(
            "orchestrator",
            "lane_start",
            f"start-{worker}",
            {"lane": f"lane-{worker}", "worker": worker, "branch": f"b-{worker}", "work_items": []},
        )


def observed(worker: str, number: int, state: str, sha: str | None = None) -> ObservedPull:
    return ObservedPull(
        number,
        f"b-{worker}",
        "a" * 40,
        REPO,
        state,  # pyright: ignore[reportArgumentType]
        STAMP,
        "",
        False,
        sha,
    )


async def poll(ledger: Ledger, *pulls: ObservedPull) -> None:
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, pulls, STAMP))


async def run_all(ledger: Ledger, clock: FixedClock, sent: list[Action]) -> int:
    async def relay(action: Action) -> None:
        sent.append(action)

    runner = ProjectRuntime(
        ledger,
        clock,
        tick_seconds=60,
        action_attempts=2,
        delivery_routes=ROUTES,
        handlers={SWITCHBOARD_SEND: relay},
    )
    count = 0
    while await runner.run_one_action():
        count += 1
    return count


async def unrouted_items(ledger: Ledger) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind == LANE_MERGE_UNROUTED]


async def test_each_worker_gets_one_message_and_a_restart_adds_none(tmp_path: Path) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        await poll(ledger, *(observed(w, n, "open") for n, w in enumerate(sorted(WORKERS), 1)))
        await poll(
            ledger,
            *(observed(w, n, "merged", MERGE_SHA) for n, w in enumerate(sorted(WORKERS), 1)),
        )
        events = [e for e in await ledger.events_after(0, limit=250) if e.kind == MERGE_OBSERVED]
        assert len(events) == 3
        assert await run_all(ledger, clock, sent) == 2  # codex and claude; unrouted has none

        [message] = [action.payload for action in sent]
        assert message["to"] == "fixture-peer"
        assert message["body"] == f"Pull request #2 of lane lane-codex merged as {MERGE_SHA}."
        lease = (await ledger.execute("drain", "outbox_lease", "lease-1", {})).result["lease"]
        assert lease["session_id"] == "fixture-session"
        assert lease["text"] == f"Pull request #1 of lane lane-claude merged as {MERGE_SHA}."

        [item] = await unrouted_items(ledger)
        assert item.role == "orchestrator"
        assert (item.context["lane"], item.context["worker"]) == ("lane-unrouted", "unrouted")
        assert item.context["merge_sha"] == MERGE_SHA

    async with open_ledger(tmp_path, clock) as ledger:
        later: list[Action] = []
        await poll(ledger, observed("codex", 2, "merged", MERGE_SHA))
        await poll(ledger, observed("claude", 1, "merged", MERGE_SHA))
        assert await run_all(ledger, clock, later) == 0
        assert later == []
        assert len(await unrouted_items(ledger)) == 1
        again = (await ledger.execute("drain", "outbox_lease", "lease-2", {})).result["lease"]
        assert again is None or again["action_key"] == lease["action_key"]


async def test_a_merge_commit_that_arrives_late_is_told_once_when_it_arrives(
    tmp_path: Path,
) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await start_lanes(ledger)
        await poll(ledger, observed("codex", 1, "open"))
        await poll(ledger, observed("codex", 1, "merged"))
        assert await run_all(ledger, clock, sent) == 0  # no merge commit yet: nothing to tell
        pull = await ledger.pull_request(REPO, 1)
        assert pull is not None
        await ledger.run(
            "system",
            lambda uow: uow.save_pull_request(
                replace(pull, merge_commit_sha=MERGE_SHA), merge_sha_only=True
            ),
        )
        assert await run_all(ledger, clock, sent) == 1
        assert MERGE_SHA in sent[0].payload["body"]


async def test_a_pull_request_outside_any_lane_tells_no_one(tmp_path: Path) -> None:
    clock = FixedClock()
    async with open_ledger(tmp_path, clock) as ledger:
        await poll(ledger, observed("loose", 5, "open"))
        await poll(ledger, observed("loose", 5, "merged", MERGE_SHA))
        assert await run_all(ledger, clock, []) == 0
        assert await unrouted_items(ledger) == []


def test_the_documented_configuration_loads_with_both_routes(tmp_path: Path) -> None:
    text = (Path(__file__).parent.parent / "docs" / "lane-merge-notices.md").read_text()
    block = text.split("```toml\n", 1)[1].split("```", 1)[0]
    (tmp_path / "plotroom.toml").write_text(f'data_dir = "data"\n\n{block}')
    config = load_config(tmp_path / "plotroom.toml", {})
    assert config.delivery_routes["example"] == {
        "codex-worker": DeliveryRoute("switchboard", "codex-worker"),
        "claude-worker": DeliveryRoute("claude", "22222222-2222-4222-8222-222222222222"),
    }


async def test_a_pattern_lane_is_told_when_a_pr_on_its_pattern_merges(
    tmp_path: Path,
) -> None:
    clock = FixedClock()
    sent: list[Action] = []
    async with open_ledger(tmp_path, clock) as ledger:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "pattern",
            {
                "lane": "lane-pattern",
                "worker": "codex",
                "branch": "feature/base",
                "branch_pattern": "feature/*",
                "work_items": [],
            },
        )
        pull = ObservedPull(9, "feature/other", "a" * 40, REPO, "open", STAMP, "")
        await poll(ledger, pull)
        await poll(ledger, replace(pull, state="merged", merge_commit_sha=MERGE_SHA))
        assert await run_all(ledger, clock, sent) == 1
        assert sent[0].payload["body"].startswith("Pull request #9 of lane lane-pattern merged")
