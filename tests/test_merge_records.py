"""A merge's record: commit, time, merger and auto-merge, read within one poll and completed late."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.core.github import PULL_REQUESTS
from test_merge_sha_backfill import (
    MERGE_SHA,
    MID,
    NEWER,
    NOW,
    OLD,
    REPO,
    details,
    graph,
    graph_record,
    merged,
    poll_pulls,
    requested_pr,
    running,
    seed,
)

ARMED_AT = "2026-11-27T09:59:00.000000Z"


def timeline(*events: tuple[str, str | None]) -> dict[str, Any]:
    return {
        "nodes": [
            {
                "__typename": kind,
                "createdAt": ARMED_AT,
                "actor": None if who is None else {"login": who},
            }
            for kind, who in events
        ]
    }


async def poll_once(
    ledger: Any,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    record: dict[str, Any],
    calls: list[int],
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return graph({**graph_record(requested_pr(request)), **record})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await details(ledger, clock, monkeypatch).poll(client)


async def test_hand_merge_records_merger_time_and_no_auto_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        calls: list[int] = []
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": {"login": "hand-merger"}}, calls)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert (row.merge_commit_sha, row.merged_at, row.merged_by) == (
            MERGE_SHA,
            OLD,
            "hand-merger",
        )
        assert (row.auto_merge_armed, row.auto_merge_by, row.auto_merge_at) == (False, None, None)
        assert calls == [1]


async def test_auto_merge_records_who_armed_it_and_when(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        events = timeline(("AutoMergeEnabledEvent", "arming-user"))
        await poll_once(
            ledger,
            clock,
            monkeypatch,
            {"mergedBy": {"login": "bot"}, "autoMergeTimeline": events},
            [],
        )
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merged_by == "bot"
        assert (row.auto_merge_armed, row.auto_merge_by, row.auto_merge_at) == (
            True,
            "arming-user",
            ARMED_AT,
        )


async def test_auto_merge_disabled_before_a_hand_merge_is_not_armed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        events = timeline(("AutoMergeEnabledEvent", "a"), ("AutoMergeDisabledEvent", "a"))
        await poll_once(ledger, clock, monkeypatch, {"autoMergeTimeline": events}, [])
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.auto_merge_armed is False


async def test_a_merger_that_arrives_late_is_completed_on_a_later_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        calls: list[int] = []
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": None}, calls)
        partial = await ledger.pull_request(REPO, 1)
        assert partial is not None
        assert (partial.merge_commit_sha, partial.merged_by) == (MERGE_SHA, None)
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": {"login": "late-merger"}}, calls)
        done = await ledger.pull_request(REPO, 1)
        assert done is not None
        assert (done.merged_by, done.merged_at, done.auto_merge_armed) == (
            "late-merger",
            OLD,
            False,
        )
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": {"login": "other"}}, calls)
        assert calls == [1, 1]  # a complete record is not read again


async def test_a_later_list_poll_keeps_the_merge_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": {"login": "m"}}, [])
        before = await ledger.pull_request(REPO, 1)
        assert before is not None
        await poll_pulls(ledger, replace(merged(1, MERGE_SHA), updated_at=NEWER))
        cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert cursor is not None
        after = await ledger.pull_request(REPO, 1)
        assert after is not None
        assert (after.merged_by, after.merged_at, after.auto_merge_armed) == ("m", OLD, False)
        assert after.merge_commit_sha == MERGE_SHA


async def test_the_list_poll_records_the_merge_time_without_a_detail_read(
    tmp_path: Path,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await poll_pulls(ledger, replace(merged(1, MERGE_SHA), merged_at=OLD))
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert (row.merged_at, row.merged_by, row.auto_merge_armed) == (OLD, None, None)


async def test_a_long_merged_row_without_a_merger_is_read_after_the_newer_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await poll_pulls(
            ledger, replace(merged(1, MERGE_SHA), updated_at="2026-10-01T10:00:00.000000Z")
        )
        await poll_pulls(ledger, replace(merged(2, MERGE_SHA), updated_at=NEWER))
        calls: list[int] = []
        await poll_once(ledger, clock, monkeypatch, {"mergedBy": {"login": "m"}}, calls)
        assert calls == [2, 1]  # newest first; the old row's merger is filled too (#307)
        old = await ledger.pull_request(REPO, 1)
        assert old is not None
        assert old.merged_by == "m"


async def test_rows_missing_a_merge_commit_are_read_before_rows_missing_only_a_merger(
    tmp_path: Path,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        older = replace(merged(1), updated_at=MID)
        newer = [replace(merged(n, MERGE_SHA), updated_at=NEWER) for n in (2, 3, 4)]
        await poll_pulls(ledger, older, *newer)
        pending = await ledger.github_pending_merge_shas(REPO, NOW, 2)
        assert next(pull.number for pull in pending) == 1


def test_the_merge_record_query_names_the_graphql_timeline_enums() -> None:
    from plotroom.adapters.github.read import PULL_MERGE_SHA_QUERY

    for name in (
        "AUTO_MERGE_ENABLED_EVENT",
        "AUTO_MERGE_DISABLED_EVENT",
        "AUTO_REBASE_ENABLED_EVENT",
        "AUTO_SQUASH_ENABLED_EVENT",
    ):
        assert name in PULL_MERGE_SHA_QUERY


@pytest.mark.parametrize(
    "kind", ["AutoMergeEnabledEvent", "AutoRebaseEnabledEvent", "AutoSquashEnabledEvent"]
)
async def test_auto_merge_armed_by_any_merge_method_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, _):
        await seed(ledger, 1)
        events = timeline((kind, "arming-user"))
        await poll_once(ledger, clock, monkeypatch, {"autoMergeTimeline": events}, [])
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert (row.auto_merge_armed, row.auto_merge_by) == (True, "arming-user")
