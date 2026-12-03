"""Read-only recovery of late merge identity through the actual detail poller."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubServerError, GitHubUnavailable, LocalGitHubCredential
from plotroom.adapters.github import details as github_details
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.github import (
    DETAILS,
    MAX_MERGE_SHA_ATTEMPTS,
    MERGE_SHA_ATTEMPT_PREFIX,
    PULL_REQUESTS,
    ObservedPull,
    apply_pull_poll,
)
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import MERGE_OBSERVATION_PENDING, MERGE_OBSERVED, MERGE_READY
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.unit_of_work import UnitOfWork

REPO = "fixture/repo"
API = "https://api.github.com"
HEAD = "a" * 40
MERGE_SHA = "b" * 40
OTHER_SHA = "c" * 40
OLD = "2026-11-27T10:00:00.000000Z"
MID = "2026-11-27T10:10:00.000000Z"
NEWER = "2026-11-27T10:20:00.000000Z"
NOW = "2026-11-27T11:00:00.000000Z"
SECRET_PAYLOAD_MARKER = "fixture-provider-payload-should-not-appear-in-logs"


def opened(number: int) -> ObservedPull:
    return ObservedPull(number, f"fixture/{number}", HEAD, REPO, "open", OLD, "")


def merged(number: int, sha: str | None = None) -> ObservedPull:
    return replace(opened(number), state="merged", merge_commit_sha=sha)


@asynccontextmanager
async def running(
    directory: Path,
    clock: FixedClock,
    *,
    policy: GatePolicy | None = None,
) -> AsyncGenerator[tuple[Ledger, SqliteStore]]:
    store = SqliteStore("fixture", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=policy,
        live_merge_controller=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger, store
    finally:
        await ledger.stop()
        await store.close()


async def poll_pulls(ledger: Ledger, *pulls: ObservedPull) -> None:
    cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
    assert await ledger.run("system", lambda uow: apply_pull_poll(uow, REPO, cursor, pulls, NOW))


async def seed(ledger: Ledger, *numbers: int) -> None:
    await poll_pulls(ledger, *(opened(number) for number in numbers))
    await poll_pulls(ledger, *(merged(number) for number in numbers))
    await poll_pulls(ledger, replace(opened(99), updated_at=NEWER))


def graph_record(number: int, oid: str | None = MERGE_SHA) -> dict[str, Any]:
    return {
        "number": number,
        "repository": {"nameWithOwner": REPO},
        "merged": True,
        "state": "MERGED",
        "mergedAt": OLD,
        "headRefOid": HEAD,
        "mergeCommit": None if oid is None else {"oid": oid},
        "mergedBy": {"login": "fixture-merger"},
        "autoMergeTimeline": {"nodes": []},
    }


def graph(record: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": {
                "repository": {
                    "nameWithOwner": REPO,
                    "pullRequest": record,
                }
            }
        },
    )


def rest(number: int, oid: str | None) -> dict[str, Any]:
    return {
        "number": number,
        "state": "closed",
        "merged": True,
        "merged_at": OLD,
        "updated_at": OLD,
        "head": {"sha": HEAD, "ref": f"fixture/{number}"},
        "base": {"repo": {"full_name": REPO}},
        "merge_commit_sha": oid,
    }


def requested_pr(request: httpx.Request) -> int:
    assert request.url.host == "api.github.com"
    if request.method == "POST":
        assert request.url.path == "/graphql"
        body = json.loads(request.content)
        assert body["query"].lstrip().startswith("query ")
        fields = body["variables"]
        assert (fields["owner"], fields["name"]) == ("fixture", "repo")
        return int(fields["number"])
    assert request.method == "GET"
    prefix = f"/repos/{REPO}/pulls/"
    assert request.url.path.startswith(prefix)
    return int(request.url.path.removeprefix(prefix))


def details(
    ledger: Ledger,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    phases: list[str] | None = None,
) -> GitHubDetailPoller:
    async def normal(_self: GitHubDetailPoller, _client: httpx.AsyncClient, _token: str) -> None:
        if phases is not None:
            phases.append("normal detail reads")

    monkeypatch.setattr(GitHubDetailPoller, "_poll_resources", normal)
    # The merge-commit reads share a fraction of the evidence window in real time (a quarter
    # second of the two-second window these tests use). A busy machine can spend that before the
    # first read, which would count as no try at all, so no real time passes unless a test says so.
    monkeypatch.setattr(github_details, "monotonic", lambda: 100.0)
    return GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
    )


async def audit(ledger: Ledger, pr: int) -> list[tuple[str, dict[str, Any]]]:
    return [
        (event.kind, event.fields)
        for event in await ledger.events_after(0, limit=250)
        if event.fields.get("number") == pr
    ]


async def test_old_row_finalizes_once_and_preserves_list_watermark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    async with running(tmp_path, clock) as (ledger, store):
        await poll_pulls(ledger, opened(1))
        await ledger.execute(
            "orchestrator",
            "trigger",
            "fixture-trigger",
            {
                "predicate": {"pr_merged": {"number": 1}},
                "action": {"notify_orchestrator": {"text": "fixture merge"}},
            },
        )
        before_merge = await ledger.fetch_cursor(REPO, PULL_REQUESTS)

        async def merge_with_offer(uow: UnitOfWork) -> None:
            await uow.raise_item(MERGE_READY, "1", "clerk", {"repository": REPO, "head_sha": HEAD})
            assert await apply_pull_poll(uow, REPO, before_merge, (merged(1),), NOW)

        await ledger.run("system", merge_with_offer)
        await poll_pulls(ledger, replace(opened(99), updated_at=NEWER))
        original_actions = await store.pending_actions(after=0, limit=3)
        assert len(original_actions) == 1
        expected_cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert expected_cursor is not None
        assert expected_cursor.watermark == NEWER
        old = await ledger.pull_request(REPO, 1)
        assert old is not None
        assert old.updated_at == OLD
        before = await audit(ledger, 1)
        [pending] = [fields for kind, fields in before if kind == MERGE_OBSERVATION_PENDING]
        assert pending["classification"] == "gated"

    requests: list[tuple[str, int]] = []
    phases: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        phases.append("extra read")
        number = requested_pr(request)
        requests.append((request.method, number))
        return graph(graph_record(number))

    async with (
        running(tmp_path, clock) as (ledger, store),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        poller = details(ledger, clock, monkeypatch, phases)
        await poller.poll(client)
        recovered = await ledger.pull_request(REPO, 1)
        assert recovered == replace(
            old,
            merge_commit_sha=MERGE_SHA,
            merged_at=OLD,
            merged_by="fixture-merger",
            auto_merge_armed=False,
        )
        assert await ledger.fetch_cursor(REPO, PULL_REQUESTS) == expected_cursor
        after = await audit(ledger, 1)
        assert after == [*before, (MERGE_OBSERVED, {**pending, "merge_sha": MERGE_SHA})]
        await poller.poll(client)
        assert requests == [("POST", 1)]
        assert phases == ["normal detail reads", "extra read", "normal detail reads"]
        assert await audit(ledger, 1) == after
        assert await store.pending_actions(after=0, limit=3) == original_actions

    async with (
        running(tmp_path, clock) as (ledger, store),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await details(ledger, clock, monkeypatch).poll(client)
        assert requests == [("POST", 1)]
        assert await audit(ledger, 1) == after
        assert await ledger.fetch_cursor(REPO, PULL_REQUESTS) == expected_cursor
        assert await store.pending_actions(after=0, limit=3) == original_actions


@pytest.mark.parametrize(
    "oid",
    [MERGE_SHA, OTHER_SHA, "d" * 40],
    ids=["merge-commit", "squash-commit", "rebase-base-update"],
)
async def test_explicit_rest_fallback_uses_provider_oid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    oid: str,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        pr = requested_pr(request)
        calls.append(request.method)
        if request.method == "POST":
            return graph(graph_record(pr, None))
        return httpx.Response(200, json=rest(pr, oid))

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        await details(ledger, clock, monkeypatch).poll(client)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha == oid
        assert calls == ["POST", "GET"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("number", 2),
        ("repository", {"nameWithOwner": "wrong/repo"}),
        ("headRefOid", OTHER_SHA),
        ("merged", False),
        ("state", "CLOSED"),
        ("mergedAt", None),
        ("mergeCommit", {"oid": "truncated-oid"}),
    ],
)
async def test_bad_graph_proof_leaves_pending_and_does_not_log_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    field: str,
    value: object,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        row = {**graph_record(requested_pr(request)), field: value, "body": SECRET_PAYLOAD_MARKER}
        return graph(row)

    async with (
        running(tmp_path, clock) as (ledger, store),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
        before = await audit(ledger, 1)
        await details(ledger, clock, monkeypatch).poll(client)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha is None
        assert await audit(ledger, 1) == before
        assert await ledger.fetch_cursor(REPO, PULL_REQUESTS) == cursor
        assert await store.pending_action() is None
        assert SECRET_PAYLOAD_MARKER not in caplog.text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("number", 2),
        ("base", {"repo": {"full_name": "wrong/repo"}}),
        ("head", {"sha": OTHER_SHA}),
        ("merged", False),
        ("state", "open"),
        ("merged_at", None),
        ("merge_commit_sha", None),
    ],
)
async def test_bad_rest_proof_leaves_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))

    def handle(request: httpx.Request) -> httpx.Response:
        pr = requested_pr(request)
        if request.method == "POST":
            return graph(graph_record(pr, None))
        return httpx.Response(200, json={**rest(pr, MERGE_SHA), field: value})

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        before = await audit(ledger, 1)
        await details(ledger, clock, monkeypatch).poll(client)
        assert await audit(ledger, 1) == before
        pull = await ledger.pull_request(REPO, 1)
        assert pull is not None
        assert pull.merge_commit_sha is None


async def test_bounded_attempts_rotate_across_restart_and_honor_cooldown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_details, "MAX_MERGE_SHA_READS", 2)  # a small batch to see the order
    # Provider timestamps are ahead of the local process clock throughout the test.
    clock = FixedClock(datetime.fromisoformat("2026-11-27T09:00:00Z"))
    calls: list[tuple[str, int]] = []
    limited = False
    available = False

    def handle(request: httpx.Request) -> httpx.Response:
        pr = requested_pr(request)
        calls.append((request.method, pr))
        if limited:
            return httpx.Response(
                200,
                headers={"Retry-After": "10"},
                json={
                    "errors": [{"type": "RATE_LIMITED", "message": SECRET_PAYLOAD_MARKER}],
                },
            )
        if request.method == "POST":
            return graph(graph_record(pr, MERGE_SHA if available and pr == 1 else None))
        return httpx.Response(200, json=rest(pr, None))

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1, 2, 3, 4, 5)
        await details(ledger, clock, monkeypatch).poll(client)
        # Never-attempted PRs are read newest first (by updated_at, then number), not oldest first.
        assert calls == [("POST", 5), ("GET", 5), ("POST", 4), ("GET", 4)]

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        poller = details(ledger, clock, monkeypatch)
        limited = True
        await poller.poll(client)
        assert calls[-1] == ("POST", 3)
        retry = await ledger.fetch_retry(REPO, DETAILS)
        assert retry is not None
        call_count = len(calls)
        limited = False
        await poller.poll(client)
        assert len(calls) == call_count
        clock.advance(11)
        await ledger.set_github_error(None)
        await poller.poll(client)
        assert 0 < len(calls) - call_count <= 4
        available = True
        for _ in range(4):
            call_count = len(calls)
            await poller.poll(client)
            assert len(calls) - call_count <= 4
        resolved = await ledger.pull_request(REPO, 1)
        assert resolved is not None
        assert resolved.merge_commit_sha == MERGE_SHA
        assert {pr for _, pr in calls} == {1, 2, 3, 4, 5}


async def test_concurrent_and_later_evidence_preserves_established_sha(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))

    async with running(tmp_path, clock) as (ledger, store):
        await seed(ledger, 1)

        async def handle(request: httpx.Request) -> httpx.Response:
            # A normal list result wins the race while the backfill is in flight.
            assert requested_pr(request) == 1
            await poll_pulls(ledger, merged(1, MERGE_SHA))
            return graph(graph_record(1, OTHER_SHA))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await details(ledger, clock, monkeypatch).poll(client)
        before = await audit(ledger, 1)
        await poll_pulls(ledger, merged(1, OTHER_SHA))
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha == MERGE_SHA
        assert before == await audit(ledger, 1)
        assert [fields["merge_sha"] for kind, fields in before if kind == MERGE_OBSERVED] == [
            MERGE_SHA
        ]
        assert await store.pending_action() is None


@pytest.mark.parametrize("invalid", ["partial", "oversized", "invalid-json", "unavailable"])
async def test_failed_read_can_recover_next_cycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid: str,
) -> None:
    from plotroom.adapters.github import read as github_read

    monkeypatch.setattr(github_read, "MAX_RESPONSE", 1024)
    clock = FixedClock(datetime.fromisoformat(NOW))
    successful = False

    def handle(request: httpx.Request) -> httpx.Response:
        number = requested_pr(request)
        assert request.method == "POST"
        if successful:
            return graph(graph_record(number))
        if invalid == "partial":
            body = graph(graph_record(number)).json()
            body["errors"] = [{"message": SECRET_PAYLOAD_MARKER}]
            return httpx.Response(200, json=body)
        if invalid == "oversized":
            return httpx.Response(200, content=b"x" * 1025)
        if invalid == "invalid-json":
            return httpx.Response(200, content=b'{"data":')
        return httpx.Response(503)

    async with (
        running(tmp_path, clock) as (ledger, store),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        before = await audit(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        await poller.poll(client)
        assert await audit(ledger, 1) == before
        successful = True
        await poller.poll(client)
        [result] = [fields for kind, fields in await audit(ledger, 1) if kind == MERGE_OBSERVED]
        assert result["merge_sha"] == MERGE_SHA
        assert await store.pending_action() is None


async def test_historical_row_backfills_quietly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))

    def handle(request: httpx.Request) -> httpx.Response:
        return graph(graph_record(requested_pr(request)))

    async with (
        running(tmp_path, clock) as (ledger, store),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await poll_pulls(ledger, merged(1))
        await poll_pulls(ledger, replace(opened(99), updated_at=NEWER))
        before = await audit(ledger, 1)
        await details(ledger, clock, monkeypatch).poll(client)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha == MERGE_SHA
        assert await audit(ledger, 1) == before
        assert await store.pending_action() is None


async def test_optional_read_budget_scales_to_fast_poll_freshness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    observed: list[float | None] = []
    timeout = asyncio.timeout

    def record_timeout(delay: float | None) -> asyncio.Timeout:
        observed.append(delay)
        return timeout(delay)

    async with (
        running(tmp_path, clock, policy=GatePolicy(max_age=timedelta(seconds=2))) as (ledger, _),
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: graph(graph_record(requested_pr(request)))
            )
        ) as client,
    ):
        await seed(ledger, 1, 2)
        poller = details(ledger, clock, monkeypatch)
        with monkeypatch.context() as patched:
            patched.setattr(github_details.asyncio, "timeout", record_timeout)
            patched.setattr(github_details, "monotonic", lambda: 100.0)  # no time passes
            await poller.poll(client)
    # The reads share an eighth of the two-second window, and none may outlast what is left.
    assert observed == [0.25, 0.25]


def attempt_resource(number: int) -> str:
    return f"{MERGE_SHA_ATTEMPT_PREFIX}{number}"


async def test_first_pass_reads_the_newest_merged_prs_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_details, "MAX_MERGE_SHA_READS", 2)  # a small batch to see the order
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return graph(graph_record(calls[-1]))

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        numbers = range(1, 51)
        await poll_pulls(
            ledger, *(replace(merged(n), updated_at=MID if n == 7 else OLD) for n in numbers)
        )
        await poll_pulls(ledger, replace(opened(99), updated_at=NEWER))
        poller = details(ledger, clock, monkeypatch)
        await poller.poll(client)
        # updated_at first, then the higher number.
        assert calls == [7, 50]
        newest = await ledger.pull_request(REPO, 7)
        assert newest is not None
        assert newest.merge_commit_sha == MERGE_SHA
        await poller.poll(client)
        assert calls == [7, 50, 49, 48]


async def test_always_failing_read_ends_after_bounded_attempts_and_the_rest_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        number = requested_pr(request)
        calls.append(number)
        if number == 3:
            return httpx.Response(
                404, json={"message": SECRET_PAYLOAD_MARKER}
            )  # the newest, so it is read first
        return graph(graph_record(number))

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1, 2, 3)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(MAX_MERGE_SHA_ATTEMPTS):
            clock.advance(1)
            await poller.poll(client)
        assert calls.count(3) == MAX_MERGE_SHA_ATTEMPTS
        for number in (1, 2):
            row = await ledger.pull_request(REPO, number)
            assert row is not None
            assert row.merge_commit_sha == MERGE_SHA
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(3))
        assert cursor is not None
        assert cursor.generation == MAX_MERGE_SHA_ATTEMPTS
        failing = await ledger.pull_request(REPO, 3)
        assert failing is not None
        assert cursor.watermark == f"exhausted:{failing.updated_at}:{failing.version}"
        warnings = [r for r in caplog.records if "No merge commit" in r.getMessage()]
        assert len(warnings) == 1
        assert warnings[0].levelname == "WARNING"
        assert SECRET_PAYLOAD_MARKER not in caplog.text
        calls.clear()
        for _ in range(3):
            clock.advance(1)
            await poller.poll(client)
        assert calls == []

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        # The attempt count and the end state survive a restart.
        await details(ledger, clock, monkeypatch).poll(client)
        assert calls == []
        assert await ledger.fetch_cursor(REPO, attempt_resource(3)) == cursor
    assert len([r for r in caplog.records if "No merge commit" in r.getMessage()]) == 1


async def test_failed_prs_retry_after_fresh_ones_least_recently_attempted_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_details, "MAX_MERGE_SHA_READS", 2)  # a small batch to see the order
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return httpx.Response(404)

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        poller = details(ledger, clock, monkeypatch)
        await poll_pulls(ledger, merged(1))
        await poll_pulls(ledger, replace(opened(99), updated_at=NEWER))
        await poller.poll(client)
        assert calls == [1]
        clock.advance(1)
        await poll_pulls(ledger, merged(2), merged(3))
        await poller.poll(client)
        assert calls[1:] == [3, 2]  # never attempted, newest first
        clock.advance(1)
        calls.clear()
        await poller.poll(client)
        # PR 1 was attempted longest ago, though 3 has the higher number.
        assert calls == [1, 3]


async def test_found_after_failures_is_applied_without_an_end_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    reads = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal reads
        reads += 1
        number = requested_pr(request)
        if reads < MAX_MERGE_SHA_ATTEMPTS:
            return httpx.Response(404)
        return graph(graph_record(number))

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(MAX_MERGE_SHA_ATTEMPTS):
            clock.advance(1)
            await poller.poll(client)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha == MERGE_SHA
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert cursor is not None
        assert (cursor.watermark, cursor.generation) == ("", MAX_MERGE_SHA_ATTEMPTS)
        assert "No merge commit" not in caplog.text


async def test_exhausted_pr_is_selected_again_with_a_fresh_count_once_it_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return httpx.Response(404)

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(MAX_MERGE_SHA_ATTEMPTS + 1):
            clock.advance(1)
            await poller.poll(client)
        assert len(calls) == MAX_MERGE_SHA_ATTEMPTS
        before = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert before is not None
        assert before.watermark.startswith("exhausted:")
        await poll_pulls(ledger, replace(merged(1), updated_at=NOW))
        clock.advance(1)
        await poller.poll(client)
        assert len(calls) == MAX_MERGE_SHA_ATTEMPTS + 1
        after = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert after is not None
        assert (after.watermark, after.generation) == ("", 1)


async def test_rate_limited_read_is_an_attempt_but_never_an_end_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    limited = False
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        if limited:
            return httpx.Response(
                200,
                headers={"Retry-After": "10"},
                json={"errors": [{"type": "RATE_LIMITED", "message": SECRET_PAYLOAD_MARKER}]},
            )
        return httpx.Response(404)

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1, 2)
        poller = details(ledger, clock, monkeypatch)
        limited = True
        await poller.poll(client)
        assert calls == [2]  # the limit stopped the pass after one read
        first = await ledger.fetch_cursor(REPO, attempt_resource(2))
        assert first is not None
        assert (first.watermark, first.generation) == ("", 1)
        assert await ledger.fetch_retry(REPO, DETAILS) is not None
        limited = False
        for _ in range(MAX_MERGE_SHA_ATTEMPTS * 2):
            clock.advance(11)
            await ledger.set_github_error(None)
            await poller.poll(client)
        # Rate limits count toward the bound, so PR 2 ended sooner than five failed reads.
        assert calls.count(2) == MAX_MERGE_SHA_ATTEMPTS
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(2))
        assert cursor is not None
        assert cursor.watermark.startswith("exhausted:")
        assert cursor.generation == MAX_MERGE_SHA_ATTEMPTS


@pytest.mark.parametrize("failure", ["refused", "server-error", "transport", "timeout"])
async def test_failures_that_say_nothing_about_the_pr_never_end_the_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    plain = False
    calls: list[int] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        if plain:
            return httpx.Response(404)
        if failure == "refused":
            return httpx.Response(401, json={"message": SECRET_PAYLOAD_MARKER})
        if failure == "server-error":
            return httpx.Response(503, json={"message": SECRET_PAYLOAD_MARKER})
        if failure == "transport":
            raise httpx.ConnectError(SECRET_PAYLOAD_MARKER)
        await asyncio.sleep(5)
        return graph(graph_record(1))

    attempts = MAX_MERGE_SHA_ATTEMPTS + 1
    async with (
        running(tmp_path, clock, policy=GatePolicy(max_age=timedelta(seconds=2))) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(attempts):
            clock.advance(1)
            await ledger.set_github_error(None)
            await poller.poll(client)
        assert calls == [1] * attempts
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert cursor is not None
        assert (cursor.watermark, cursor.generation) == ("", attempts)
        assert [pull.number for pull in await ledger.github_pending_merge_shas(REPO, NOW, 2)] == [1]
        assert "No merge commit" not in caplog.text
        # A later conclusive failure (a 404), at or past the bound, does end it.
        plain = True
        clock.advance(1)
        await ledger.set_github_error(None)
        await poller.poll(client)
        ended = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert ended is not None
        assert ended.watermark.startswith("exhausted:")
        assert await ledger.github_pending_merge_shas(REPO, NOW, 2) == ()
        assert len([r for r in caplog.records if "No merge commit" in r.getMessage()]) == 1
        assert SECRET_PAYLOAD_MARKER not in caplog.text


@pytest.mark.parametrize(
    ("status", "server_error"),
    [(500, True), (502, True), (503, True), (404, False), (400, False)],
)
async def test_only_server_errors_raise_github_server_error(
    status: int, server_error: bool
) -> None:
    client = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status))
    ) as http:
        with pytest.raises(GitHubUnavailable) as raised:
            await client.get(http, "TOKEN", f"/repos/{REPO}/pulls/1")
    assert isinstance(raised.value, GitHubServerError) is server_error


def graph_errors(*errors: dict[str, str]) -> httpx.Response:
    return httpx.Response(200, json={"data": None, "errors": list(errors)})


@pytest.mark.parametrize(
    "error",
    [
        {"type": "FORBIDDEN", "message": "denied"},
        {"type": "UNAUTHORIZED", "message": "denied"},
        {"type": "OTHER", "message": "Resource not accessible by personal access token"},
        {"message": "Forbidden"},
    ],
    ids=["forbidden", "unauthorized", "not-accessible", "forbidden-message"],
)
async def test_graphql_authorization_errors_never_end_the_retries_and_recover_on_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: dict[str, str],
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    granted = False
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        number = requested_pr(request)
        calls.append(number)
        if granted:
            return graph(graph_record(number))
        return graph_errors(error)

    attempts = MAX_MERGE_SHA_ATTEMPTS + 2
    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(attempts):
            clock.advance(1)
            await ledger.set_github_error(None)
            await poller.poll(client)
        assert calls == [1] * attempts
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert cursor is not None
        assert (cursor.watermark, cursor.generation) == ("", attempts)
        assert [pull.number for pull in await ledger.github_pending_merge_shas(REPO, NOW, 2)] == [1]
        assert "No merge commit" not in caplog.text
        granted = True
        clock.advance(1)
        await ledger.set_github_error(None)
        await poller.poll(client)
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert row.merge_commit_sha == MERGE_SHA


async def test_other_graphql_errors_still_count_toward_the_end_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return graph_errors({"type": "NOT_FOUND", "message": "Could not resolve to a PullRequest"})

    async with (
        running(tmp_path, clock) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1)
        poller = details(ledger, clock, monkeypatch)
        for _ in range(MAX_MERGE_SHA_ATTEMPTS + 1):
            clock.advance(1)
            await ledger.set_github_error(None)
            await poller.poll(client)
        assert len(calls) == MAX_MERGE_SHA_ATTEMPTS
        cursor = await ledger.fetch_cursor(REPO, attempt_resource(1))
        assert cursor is not None
        assert cursor.watermark.startswith("exhausted:")
        assert await ledger.github_pending_merge_shas(REPO, NOW, 2) == ()


async def test_the_backfill_reads_a_bounded_batch_each_poll_and_finishes_a_long_history(
    tmp_path: Path,
) -> None:
    # The merged PRs are a month old, past the window that once kept their mergers unread.
    clock = FixedClock(datetime.fromisoformat(NOW) + timedelta(days=30))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return graph(graph_record(calls[-1]))

    total = 3 * github_details.MAX_MERGE_SHA_READS + 4
    async with (
        running(tmp_path, clock, policy=GatePolicy(max_age=timedelta(seconds=120))) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await poll_pulls(ledger, *(merged(n) for n in range(1, total + 1)))
        await poll_pulls(ledger, replace(opened(999), updated_at=NEWER))
        poller = GitHubDetailPoller(
            ledger,
            clock,
            GitHubReadClient(API, REPO),
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        )

        async def nothing(_client: httpx.AsyncClient, _token: str) -> None:
            return None

        poller._poll_resources = nothing  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
        polls = 0
        while len(set(calls)) < total:
            before = len(calls)
            await poller.poll(client)
            assert 0 < len(calls) - before <= github_details.MAX_MERGE_SHA_READS
            polls += 1
            assert polls <= 4  # ceil(total / batch): it finishes, at the documented rate
        for number in (1, total):
            row = await ledger.pull_request(REPO, number)
            assert row is not None
            assert row.merge_commit_sha == MERGE_SHA
            assert row.merged_by == "fixture-merger"
        await poller.poll(client)
        assert len(calls) == total  # nothing is read twice once the record is whole


async def test_no_read_starts_when_too_little_of_the_window_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(datetime.fromisoformat(NOW))
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(requested_pr(request))
        return graph(graph_record(calls[-1]))

    async with (
        running(tmp_path, clock, policy=GatePolicy(max_age=timedelta(seconds=120))) as (ledger, _),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client,
    ):
        await seed(ledger, 1, 2)
        poller = details(ledger, clock, monkeypatch)
        ticks = iter([0.0, 14.9, 14.9, 14.9])  # the deadline is 15 s out; 0.1 s remain
        monkeypatch.setattr(github_details, "monotonic", lambda: next(ticks))
        await poller.poll(client)
        assert calls == []
        row = await ledger.pull_request(REPO, 1)
        assert row is not None
        assert await ledger.fetch_cursor(REPO, attempt_resource(1)) is None  # not even a try
