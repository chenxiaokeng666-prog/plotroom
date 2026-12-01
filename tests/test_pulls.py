"""The prs listing: every field, state filter, budgeted pages, lane from the lane table."""

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.envelope import ok
from plotroom.core.events import LedgerError, NewEvent
from plotroom.core.github import ObservedPull, apply_pull_poll
from plotroom.core.github_projection import LABELS, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_VERDICT
from plotroom.core.snapshot import estimate_tokens, render_pulls
from plotroom.core.unit_of_work import UnitOfWork

REPO = "fixture/repo"
NOW = "2026-11-30T12:00:00.000000Z"
HEAD = "a" * 40
MERGE = "b" * 40
CREATED = "2026-11-30T10:00:00.000000Z"


def observed(number: int, state: str = "open", *, title: str | None = None) -> ObservedPull:
    return ObservedPull(
        number,
        f"worker/{number}",
        HEAD,
        REPO,
        state,  # pyright: ignore[reportArgumentType]
        CREATED,
        "",
        False,
        MERGE if state == "merged" else None,
        CREATED if state == "merged" else None,
        title or f"Title {number}",
    )


async def build(tmp_path: Path) -> tuple[Ledger, SqliteStore]:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"w1"}), github_repository=REPO),
        FixedClock(datetime.fromisoformat(NOW)),
        github_repository=REPO,
    )
    ledger.start()
    await ledger.set_github_error(None)
    return ledger, store


async def project(ledger: Ledger, *pulls: ObservedPull) -> None:
    cursor = await ledger.fetch_cursor(REPO, "pull_requests")
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, pulls, NOW))


async def test_listing_carries_every_field_for_open_and_merged_pulls(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await project(ledger, observed(1), observed(2, "merged"), observed(3, "closed"))
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "r1",
            {"lane": "L1", "worker": "w1", "branch": "worker/1", "work_items": []},
        )
        done = await ledger.pull_request(REPO, 2)
        assert done is not None

        async def enrich(uow: UnitOfWork) -> None:
            await uow.save_pull_request(
                replace(
                    done,
                    merged_by="the-merger",
                    auto_merge_armed=True,
                    auto_merge_by="the-armer",
                    auto_merge_at=CREATED,
                ),
                merge_sha_only=True,
            )
            await uow.save_github_resource(
                REPO, LABELS, "1", GitHubResource((), attributes={"labels": {"b": None, "a": "x"}})
            )

        await ledger.run("system", enrich)
        _, rows = await ledger.read_pulls("clerk", None, 0, 10)
        by_number = {row.pull.number: row.render() for row in rows}
        assert list(by_number) == [3, 2, 1]
        assert by_number[1] == {
            "number": 1,
            "title": "Title 1",
            "head_sha": HEAD,
            "branch": "worker/1",
            "state": "open",
            "draft": False,
            "merge_state": "unevaluated",
            "labels": ["a", "b"],
            "merged_at": None,
            "merge_commit": None,
            "merged_by": None,
            "auto_merge": {"armed": None, "by": None, "at": None},
            "lane": "L1",
            "as_of": NOW,
        }
        assert by_number[2]["merge_state"] == "merged"
        assert by_number[2]["merge_commit"] == MERGE
        assert by_number[2]["merged_at"] == CREATED
        assert by_number[2]["merged_by"] == "the-merger"
        assert by_number[2]["auto_merge"] == {"armed": True, "by": "the-armer", "at": CREATED}
        assert by_number[2]["labels"] is None
        assert by_number[2]["lane"] is None
        assert by_number[3]["merge_state"] == "closed"
    finally:
        await ledger.stop()
        await store.close()


async def test_state_filter_and_roles(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await project(ledger, observed(1), observed(2, "merged"))
        _, merged_rows = await ledger.read_pulls("orchestrator", "merged", 0, 10)
        assert [row.pull.number for row in merged_rows] == [2]
        _, open_rows = await ledger.read_pulls("orchestrator", "open", 0, 10)
        assert [row.pull.number for row in open_rows] == [1]
        with pytest.raises(LedgerError) as bad:
            await ledger.read_pulls("orchestrator", "draft", 0, 10)
        assert bad.value.code == "invalid"
        with pytest.raises(LedgerError) as forbidden:
            await ledger.read_pulls("worker:w1", None, 0, 10)
        assert forbidden.value.code == "forbidden"
    finally:
        await ledger.stop()
        await store.close()


async def test_open_pull_shows_the_gate_verdict_for_its_current_head(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await project(ledger, observed(1))

        async def verdict(uow: UnitOfWork) -> None:
            fields = {
                "repository": REPO,
                "number": 1,
                "head_sha": HEAD,
                "verdict": "REFUSE",
                "reasons": [{"code": "checks_pending", "detail": "x", "exit_class": 2}],
                "exit_class": 2,
            }
            result = await uow.append(NewEvent("core", MERGE_VERDICT, "k", fields, "REFUSE #1"))
            await uow.save_merge_verdict(REPO, 1, result.event.seq)

        await ledger.run("system", verdict)
        _, [row] = await ledger.read_pulls("clerk", "open", 0, 10)
        assert (row.merge_state, row.render()["refusals"]) == ("REFUSE", ["checks_pending"])
        pull = await ledger.pull_request(REPO, 1)
        assert pull is not None
        await ledger.run(
            "system", lambda uow: uow.save_pull_request(replace(pull, head_sha="c" * 40))
        )
        _, [stale] = await ledger.read_pulls("clerk", "open", 0, 10)
        assert stale.merge_state == "unevaluated"
        assert "refusals" not in stale.render()
    finally:
        await ledger.stop()
        await store.close()


async def test_pages_stay_within_the_budget_and_continue_from_next_offset(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await project(ledger, *(observed(n, title="t" * 120) for n in range(1, 31)))
        budget = 900
        seen: list[int] = []
        offset = 0
        while True:
            cursor, rows = await ledger.read_pulls("clerk", "open", offset, 65)
            page = render_pulls(cursor, rows[:64], offset, budget, has_more=len(rows) > 64)
            assert estimate_tokens(json.dumps(ok(page), ensure_ascii=False, indent=2)) <= budget
            seen += [row["number"] for row in page["pulls"]]
            assert page["pulls"]
            if "next_offset" not in page:
                break
            offset = page["next_offset"]
        assert seen == list(range(30, 0, -1))
    finally:
        await ledger.stop()
        await store.close()


async def test_a_pattern_lane_and_an_archived_lane_own_their_pulls(tmp_path: Path) -> None:
    ledger, store = await build(tmp_path)
    try:
        await project(ledger, observed(1), observed(2, "merged"), observed(3))
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "pattern",
            {
                "lane": "pattern-lane",
                "worker": "w1",
                "branch": "worker/ignored",
                "branch_pattern": "worker/[12]",
                "work_items": [],
            },
        )
        _, rows = await ledger.read_pulls("clerk", None, 0, 10)
        assert {row.pull.number: row.lane for row in rows} == {
            3: None,
            2: "pattern-lane",
            1: "pattern-lane",
        }
        await ledger.execute("orchestrator", "lane_archive", "archive", {"lane": "pattern-lane"})
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "again",
            {"lane": "second", "worker": "w1", "branch": "worker/3", "work_items": []},
        )
        _, rows = await ledger.read_pulls("clerk", None, 0, 10)
        assert {row.pull.number: row.lane for row in rows} == {
            3: "second",
            2: "pattern-lane",
            1: "pattern-lane",
        }
    finally:
        await ledger.stop()
        await store.close()
