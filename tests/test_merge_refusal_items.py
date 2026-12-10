"""A merge_refusal item stays one open item while a refusal holds for one open pull request."""

from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.events import format_time
from plotroom.core.github_projection import (
    CHECKS,
    FAILING,
    MAIN,
    MAIN_CI,
    REFUSED,
    GitHubRecord,
    GitHubResource,
)
from plotroom.core.ledger import Ledger
from plotroom.core.unit_of_work import UnitOfWork
from test_branch_updates import HEAD, NEXT, REPO, TIP, WORKFLOW, observe
from test_controller_fixture_merge import runtime_for

REPORTED = "core.merge_refusal_reported"
DELIVERED = "core.merge_refusal_delivered"
type Row = dict[str, Any]
type Fixture = tuple[SqliteStore, Ledger]


@pytest.fixture
async def fixture(tmp_path: Path) -> AsyncGenerator[Fixture]:
    store, ledger, _ = await runtime_for(tmp_path, FixedClock(), None, on=False)
    try:
        yield store, ledger
    finally:
        await ledger.stop()
        await store.close()


async def refusal_rows(store: SqliteStore, *roles: str) -> list[Row]:
    """Every merge_refusal change row addressed to the given roles, oldest first.

    The orchestrator's change feed carries every role's rows, so rows are filtered by owner.
    """
    rows: list[Row] = []
    cursor = 0
    while (row := (await store.first_item_change("orchestrator", cursor))[1]) is not None:
        cursor = row["seq"]
        if row["kind"] == "merge_refusal" and row["role"] in roles:
            rows.append(row)
    return rows


async def kinds(ledger: Ledger, kind: str) -> list[str]:
    return [
        f"{event.fields['head_sha'][:1]}:{event.fields.get('reason', {}).get('code', '')}"
        f"{event.fields.get('recipient', '')}"
        for event in await ledger.events_after(0)
        if event.kind == kind
    ]


def reasons(rows: list[Row]) -> list[str]:
    return [f"{row['state']}:{row['context']['reason']['code']}" for row in rows]


async def test_a_refusal_that_holds_keeps_one_item_across_evaluations(fixture: Fixture) -> None:
    store, ledger = fixture
    for version in range(1, 5):
        await observe(ledger, unresolved=True, version=version)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == ["open:review_threads_unresolved"]
    assert len(await kinds(ledger, REPORTED)) == len(await kinds(ledger, DELIVERED)) == 1


async def test_a_changed_reason_updates_the_item_in_place(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await observe(ledger, main_red=True)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == ["open:review_threads_unresolved", "open:main_red"]
    assert {row["id"] for row in rows} == {rows[0]["id"]}
    assert all(row["state"] == "open" for row in rows)
    assert len(await kinds(ledger, REPORTED)) == len(await kinds(ledger, DELIVERED)) == 2


async def test_a_changed_detail_updates_the_item_in_place(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await observe(ledger, complete=False)
    await observe(ledger, unresolved=True)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [
        "open:review_threads_unresolved",
        "open:overlap_unreadable",
        "open:review_threads_unresolved",
    ]
    assert len({row["id"] for row in rows}) == 1
    # The first reason returned: its events already exist, so only the item is updated.
    assert len(await kinds(ledger, REPORTED)) == len(await kinds(ledger, DELIVERED)) == 2


async def test_a_quiet_reason_closes_the_item_and_an_actionable_one_reopens_it(
    fixture: Fixture,
) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await observe(ledger, pending=True)
    assert reasons(await refusal_rows(store, "orchestrator")) == [
        "open:review_threads_unresolved",
        "closed:review_threads_unresolved",
    ]
    await observe(ledger, unresolved=True)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [
        "open:review_threads_unresolved",
        "closed:review_threads_unresolved",
        "open:review_threads_unresolved",
    ]
    assert rows[2]["id"] != rows[0]["id"]
    assert len(await kinds(ledger, REPORTED)) == len(await kinds(ledger, DELIVERED)) == 1


async def test_a_merge_verdict_closes_the_item(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await observe(ledger, overlap=False)
    assert reasons(await refusal_rows(store, "orchestrator")) == [
        "open:review_threads_unresolved",
        "closed:review_threads_unresolved",
    ]


async def test_a_changed_owner_closes_the_item_and_opens_one_for_the_new_owner(
    fixture: Fixture,
) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "bind-ownership",
        {"lane": "feature", "worker": "worker", "branch": "work", "work_items": []},
    )
    await observe(ledger, unresolved=True, version=2)
    old = await refusal_rows(store, "orchestrator")
    new = await refusal_rows(store, "worker:worker")
    assert [row["state"] for row in old] == ["open", "closed"]
    assert [row["state"] for row in new] == ["open"]
    assert new[0]["id"] != old[0]["id"]
    assert await kinds(ledger, DELIVERED) == ["a:orchestrator", "a:worker:worker"]
    assert len(await kinds(ledger, REPORTED)) == 1


async def test_a_lane_changing_reason_keeps_the_owner_item_open(fixture: Fixture) -> None:
    store, ledger = fixture
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "bind-ownership",
        {"lane": "feature", "worker": "worker", "branch": "work", "work_items": []},
    )
    await observe(ledger, unresolved=True)
    await observe(ledger, main_red=True)
    rows = await refusal_rows(store, "worker:worker")
    assert reasons(rows) == ["open:review_threads_unresolved", "open:main_red"]
    assert len({row["id"] for row in rows}) == 1


UNRESOLVED = "review_threads_unresolved"


async def lose_checks(ledger: Ledger, *, refused: int | None = None) -> None:
    """Replace the head's checks with an incomplete read, optionally with a recorded refusal."""

    async def write(uow: UnitOfWork) -> None:
        attributes = {} if refused is None else {REFUSED: {"status": refused}}
        resource = GitHubResource(
            (), complete=False, attributes=attributes, as_of=format_time(uow.now())
        )
        await uow.save_github_resource(REPO, CHECKS, HEAD, resource)

    await ledger.run("system", write)


async def evaluate_again(ledger: Ledger) -> None:
    """Bump the pull request's version so the controller evaluates it once more."""

    async def write(uow: UnitOfWork) -> None:
        pull = await uow.pull_request(REPO, 7)
        assert pull is not None
        await uow.save_pull_request(replace(pull, version=pull.version + 1))

    await ledger.run("system", write)


async def test_an_outage_keeps_the_open_item_with_its_prior_reason(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await ledger.set_github_error("outage")
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "pr_unavailable"
    await ledger.set_github_error("outage continues")
    assert reasons(await refusal_rows(store, "orchestrator")) == [f"open:{UNRESOLVED}"]
    await ledger.set_github_error(None)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [f"open:{UNRESOLVED}"]
    assert await kinds(ledger, REPORTED) == [f"a:{UNRESOLVED}"]


async def test_a_checks_gap_that_persists_holds_the_item_until_it_clears(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await lose_checks(ledger)
    for _ in range(3):
        await evaluate_again(ledger)
        assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "checks_unreadable"
    assert reasons(await refusal_rows(store, "orchestrator")) == [f"open:{UNRESOLVED}"]
    assert await kinds(ledger, REPORTED) == [f"a:{UNRESOLVED}"]
    # The gap ends and the same reason holds: still one item, one row.
    await observe(ledger, unresolved=True, version=10)
    assert reasons(await refusal_rows(store, "orchestrator")) == [f"open:{UNRESOLVED}"]
    # The gap ends and the PR is clear: the item closes.
    await lose_checks(ledger)
    await observe(ledger, overlap=False, version=11)
    assert reasons(await refusal_rows(store, "orchestrator")) == [
        f"open:{UNRESOLVED}",
        f"closed:{UNRESOLVED}",
    ]


async def test_a_held_item_survives_one_gap_turning_into_another(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await lose_checks(ledger)
    await ledger.set_github_error("outage")
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "pr_unavailable"
    await ledger.set_github_error(None)
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "checks_unreadable"
    assert reasons(await refusal_rows(store, "orchestrator")) == [f"open:{UNRESOLVED}"]
    assert await kinds(ledger, REPORTED) == [f"a:{UNRESOLVED}"]


async def test_a_new_owner_during_a_gap_is_told_the_held_reason(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await lose_checks(ledger)
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "bind-ownership",
        {"lane": "feature", "worker": "worker", "branch": "work", "work_items": []},
    )
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "checks_unreadable"
    old = await refusal_rows(store, "orchestrator")
    new = await refusal_rows(store, "worker:worker")
    assert reasons(old) == [f"open:{UNRESOLVED}", f"closed:{UNRESOLVED}"]
    assert reasons(new) == [f"open:{UNRESOLVED}"]
    assert new[0]["id"] != old[0]["id"]
    assert await kinds(ledger, REPORTED) == [f"a:{UNRESOLVED}"]
    assert await kinds(ledger, DELIVERED) == ["a:orchestrator", "a:worker:worker"]
    await evaluate_again(ledger)
    assert reasons(await refusal_rows(store, "worker:worker")) == [f"open:{UNRESOLVED}"]


async def test_a_recorded_refusal_of_the_checks_is_an_ordinary_reason(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await lose_checks(ledger, refused=403)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [f"open:{UNRESOLVED}", "open:checks_unreadable"]
    assert "403" in rows[1]["context"]["reason"]["detail"]
    assert len({row["id"] for row in rows}) == 1
    # Later gaps do not hide it, and it does not hide a later clear verdict.
    await ledger.set_github_error("outage")
    await ledger.set_github_error(None)
    assert reasons(await refusal_rows(store, "orchestrator"))[:2] == [
        f"open:{UNRESOLVED}",
        "open:checks_unreadable",
    ]
    assert rows[1]["context"]["reason"]["detail"] in {
        row["context"]["reason"]["detail"] for row in await refusal_rows(store, "orchestrator")
    }


async def test_a_moved_head_for_the_same_owner_updates_the_item_in_place(
    fixture: Fixture,
) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await observe(ledger, unresolved=True, head=NEXT, version=2)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [f"open:{UNRESOLVED}", f"open:{UNRESOLVED}"]
    assert len({row["id"] for row in rows}) == 1
    assert [row["context"]["head_sha"] for row in rows] == [HEAD, NEXT]
    assert await kinds(ledger, REPORTED) == [f"a:{UNRESOLVED}", f"d:{UNRESOLVED}"]


async def test_a_moved_head_during_an_outage_does_not_hold_the_old_head_item(
    fixture: Fixture,
) -> None:
    store, ledger = fixture
    await observe(ledger, unresolved=True)
    await ledger.set_github_error("outage")

    async def move(uow: UnitOfWork) -> None:
        pull = await uow.pull_request(REPO, 7)
        assert pull is not None
        await uow.save_pull_request(replace(pull, head_sha=NEXT, version=pull.version + 1))

    await ledger.run("system", move)
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == [f"open:{UNRESOLVED}", f"closed:{UNRESOLVED}"]


async def move_tip(ledger: Ledger, tip: str) -> None:
    """A new green default-branch tip that no comparison has been read against yet."""

    async def write(uow: UnitOfWork) -> None:
        now = format_time(uow.now())
        refs = {"branch": "main", "head_sha": tip}
        run = GitHubRecord(
            "2/1",
            "workflow_run",
            {"id": 2, "head_sha": tip, "status": "completed", "conclusion": "success"},
        )
        await uow.save_github_resource(
            REPO, MAIN, "", GitHubResource((), attributes=refs, as_of=now)
        )
        ci = GitHubResource((run,), attributes={**refs, "workflow": WORKFLOW}, as_of=now)
        await uow.save_github_resource(REPO, MAIN_CI, "", ci)

    await ledger.run("system", write)


async def test_a_comparison_not_read_for_a_new_tip_opens_no_item(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, overlap=False)
    await move_tip(ledger, NEXT)
    verdict = await ledger.merge_gate("clerk", 7)
    assert verdict.reasons[0].code == "overlap_not_compared"
    assert TIP[:8] in verdict.reasons[0].detail
    assert await refusal_rows(store, "orchestrator") == []
    assert await kinds(ledger, REPORTED) == []


async def test_a_comparison_not_read_for_a_new_tip_holds_the_open_item(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, overlap=True)
    await move_tip(ledger, NEXT)
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "overlap_not_compared"
    assert reasons(await refusal_rows(store, "orchestrator")) == ["open:stale_ci"]
    assert await kinds(ledger, REPORTED) == ["a:stale_ci"]


async def test_a_new_head_whose_checks_are_not_read_opens_no_item(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, overlap=False)

    async def move(uow: UnitOfWork) -> None:
        pull = await uow.pull_request(REPO, 7)
        assert pull is not None
        await uow.save_pull_request(replace(pull, head_sha=NEXT, version=pull.version + 1))

    await ledger.run("system", move)
    assert (await ledger.merge_gate("clerk", 7)).reasons[0].code == "checks_not_read"
    assert await refusal_rows(store, "orchestrator") == []
    assert await kinds(ledger, REPORTED) == []


async def test_a_checks_read_that_keeps_failing_is_reported_once(fixture: Fixture) -> None:
    store, ledger = fixture
    await observe(ledger, overlap=False)
    await lose_checks(ledger)  # one failed read: the plain reason opens the item
    rows = await refusal_rows(store, "orchestrator")
    assert reasons(rows) == ["open:checks_unreadable"]
    assert rows[0]["context"]["reason"]["detail"] == "could not read the checks"

    async def keep_failing(uow: UnitOfWork) -> None:
        now = format_time(uow.now())
        streak = {"since": "2026-11-22T11:00:00Z", "last_seen": now, "error": "ConnectError"}
        resource = GitHubResource((), complete=False, attributes={FAILING: streak}, as_of=now)
        await uow.save_github_resource(REPO, CHECKS, HEAD, resource)

    await ledger.run("system", keep_failing)
    rows = await refusal_rows(store, "orchestrator")
    # The item shows when the read began failing, and the streak is still one report.
    assert rows[-1]["context"]["reason"]["detail"] == (
        "could not read the checks: the check runs read has failed since 2026-11-22T11:00:00Z"
    )
    assert len({row["id"] for row in rows}) == 1
    assert await kinds(ledger, REPORTED) == ["a:checks_unreadable"]
