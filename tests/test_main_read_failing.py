"""A default-branch read that keeps failing says why, since when, and on the board and verdict."""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import (
    GitHubPoller,
    GitHubUnavailable,
    LocalGitHubCredential,
    PullRequestFetcher,
)
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError, format_time
from plotroom.core.github import GitHubSummary
from plotroom.core.github_projection import (
    COMMIT_STATUSES,
    KODUS_REVIEW,
    MAIN,
    MAIN_CI,
    GitHubResource,
)
from plotroom.core.lanes import Lane
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.next_items import Item
from plotroom.core.snapshot import render_snapshot
from test_github_details import API, MAIN_SHA, REPO, SECOND, Fixture
from test_merge_gate_main import WORKFLOW, run

RUNS = "/actions/runs"
CI_RUNS = f"/actions/workflows/{WORKFLOW}/runs"
STATUSES = f"/commits/{SECOND}/statuses"
SECRET = "do-not-log-this"
FAILING = "GitHub projection refresh failed"


@dataclass
class Provider:
    """The detail poller's provider, with the reads a test selects made to fail."""

    fixture: Fixture = field(default_factory=Fixture)
    # Path under the repository -> an HTTP status, "timeout" or "garbage".
    faults: dict[str, int | str] = field(default_factory=lambda: dict[str, int | str]())
    headers: dict[str, str] = field(default_factory=lambda: dict[str, str]())
    ci: str = "success"  # the conclusion of the tip's run of the CI workflow

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        fault = self.faults.get(path)
        if fault == "timeout":
            raise httpx.ReadTimeout(SECRET, request=request)
        if fault == "garbage":
            return httpx.Response(200, json={"unexpected": SECRET})
        if isinstance(fault, int):
            return httpx.Response(fault, headers=self.headers, json={"message": SECRET})
        if path.startswith("/compare/"):
            return httpx.Response(404)  # the comparison itself is not under test
        if path == CI_RUNS:
            runs = [run(2, self.ci, MAIN_SHA)]
            return httpx.Response(200, json={"total_count": 1, "workflow_runs": runs})
        return self.fixture.handle(request)


@dataclass
class Harness:
    ledger: Ledger
    clock: FixedClock
    provider: Provider
    pulls: GitHubPoller
    details: GitHubDetailPoller
    client: httpx.AsyncClient

    async def poll(self, after: float = 1) -> None:
        self.clock.advance(after)
        await self.pulls.poll(self.client)
        await self.details.poll(self.client)

    def now(self) -> str:
        return format_time(self.clock.now())

    async def row(self, resource: str, scope: str = "") -> GitHubResource:
        found = await self.ledger.github_resource(REPO, resource, scope)
        assert found is not None
        return found

    async def board(self) -> dict[str, Any]:
        (
            (cursor, items, lanes, details),
            github,
            counts,
            claims,
            freeze,
            error,
        ) = await self.ledger.snapshot_observation("clerk")
        return render_snapshot(
            "demo",
            cursor,
            items,
            lanes,
            4000,
            lane_details=details,
            github=github,
            github_error=error,
            claim_count=claims,
            trigger_counts=counts,
            freeze_reason=freeze,
        )

    async def reasons(self) -> dict[str, str]:
        verdict = await self.ledger.merge_gate("clerk", 4)
        return {reason.code: reason.detail for reason in verdict.reasons}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    provider = Provider()
    provider.fixture.step = 2  # a head whose one check passed
    provider.fixture.resolve_last_thread = True
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    policy = GatePolicy(1, ci_workflow=WORKFLOW)
    ledger = Ledger(
        store,
        build_catalog(github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=policy,
    )
    ledger.start()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    pulls = GitHubPoller(ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1)
    details = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        credential,
        ci_workflow=WORKFLOW,
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handle)) as client:
            yield Harness(ledger, clock, provider, pulls, details, client)
    finally:
        await ledger.stop()
        await store.close()


def main_reason(resource: str, since: str) -> str:
    what = {
        MAIN: "the default branch's run list, which the comparison waits on",
        MAIN_CI: "the runs of the CI workflow, which judge main",
    }[resource]
    return f"the {resource} read ({what}) has failed since {since}"


def warnings(caplog: pytest.LogCaptureFixture, resource: str) -> list[dict[str, Any]]:
    return [
        vars(record)
        for record in caplog.records
        if record.getMessage().startswith(FAILING) and vars(record).get("resource") == resource
    ]


@pytest.mark.parametrize(
    ("fault", "error", "status", "endpoint"),
    [
        (503, "GitHubServerError", 503, True),
        (404, "GitHubNotFound", 404, True),
        (422, "GitHubHTTPError", 422, True),
        ("timeout", "ReadTimeout", None, True),
        ("garbage", "KeyError", None, False),
    ],
)
async def test_a_failed_read_records_and_logs_its_cause_without_provider_payload(
    harness: Harness,
    caplog: pytest.LogCaptureFixture,
    fault: int | str,
    error: str,
    status: int | None,
    endpoint: bool,
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.faults = {RUNS: fault}
    await harness.poll()

    path = f"/repos/{REPO}{RUNS}" if endpoint else None
    row = await harness.row(MAIN)
    assert not row.complete
    assert row.attributes["failing"] == {
        "since": harness.now(),
        "last_seen": harness.now(),
        "error": error,
        "status": status,
        "endpoint": path,
    }
    [record] = warnings(caplog, MAIN)
    assert (record["error"], record["status"], record["endpoint"]) == (error, status, path)
    assert error in record["msg"] % record["args"]
    assert path is None or path in record["msg"] % record["args"]
    assert status is None or f"HTTP {status}" in record["msg"] % record["args"]
    for private in (SECRET, "Bearer", "per_page"):
        assert private not in json.dumps(record, default=str)
    assert all(entry.exc_info is None for entry in caplog.records)
    # One failure is not yet a standing one: no board entry, and the plain refusal.
    assert "failing" not in (await harness.board())["github"]
    assert await harness.reasons() == {
        "overlap_unreadable": "could not compare the PR with the default branch"
    }


async def test_a_read_that_keeps_failing_stays_visible_at_a_bounded_rate(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    await harness.poll()
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    since = harness.now()
    first = await harness.row(MAIN)
    await harness.poll()
    second = await harness.row(MAIN)

    assert second.attributes["failing"]["since"] == since
    assert second.attributes["failing"]["last_seen"] == harness.now() != since
    assert second.as_of == harness.now() != first.as_of
    assert second.attributes["branch"] == "trunk"  # the last good read's facts are kept
    assert len(warnings(caplog, MAIN)) == 1
    reason = main_reason(MAIN, since)
    assert (await harness.board())["github"]["failing"] == [
        {"resource": MAIN, "since": since, "reason": reason}
    ]
    refusal = {"overlap_unreadable": f"could not compare the PR with the default branch: {reason}"}
    assert await harness.reasons() == refusal
    await harness.poll(120)
    assert await harness.reasons() == refusal  # stable from cycle to cycle
    assert len(warnings(caplog, MAIN)) == 1
    await harness.poll(8 * 60)
    assert len(warnings(caplog, MAIN)) == 2
    assert warnings(caplog, MAIN)[1]["since"] == since
    await harness.poll()
    assert len(warnings(caplog, MAIN)) == 2

    harness.provider.faults = {}
    await harness.poll()
    row = await harness.row(MAIN)
    assert row.complete
    assert "failing" not in row.attributes
    assert "failing" not in (await harness.board())["github"]
    assert "main_runs" not in json.dumps(await harness.reasons())
    # A new streak starts afresh and is said at once.
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    assert len(warnings(caplog, MAIN)) == 3
    assert (await harness.row(MAIN)).attributes["failing"]["since"] == harness.now()


async def test_a_failing_ci_read_is_named_by_the_verdict_and_the_board(harness: Harness) -> None:
    await harness.poll()
    harness.provider.faults = {CI_RUNS: "timeout"}
    await harness.poll()
    since = harness.now()
    assert await harness.reasons() == {
        "main_no_verdict": "main has no usable CI verdict: could not list the CI runs"
    }
    await harness.poll()
    reason = main_reason(MAIN_CI, since)
    assert await harness.reasons() == {
        "main_no_verdict": f"main has no usable CI verdict: could not list the CI runs: {reason}"
    }
    assert (await harness.board())["github"]["failing"] == [
        {"resource": MAIN_CI, "since": since, "reason": reason}
    ]


async def test_both_main_reads_are_listed_and_named_apart(harness: Harness) -> None:
    await harness.poll()
    harness.provider.faults = {RUNS: 500, CI_RUNS: 502}
    await harness.poll()
    since = harness.now()
    await harness.poll()
    entries = (await harness.board())["github"]["failing"]
    assert [entry["resource"] for entry in entries] == [MAIN_CI, MAIN]
    # The main rule refuses first, and its reason still names the run list.
    assert await harness.reasons() == {
        "main_no_verdict": "main has no usable CI verdict: could not list the CI runs: "
        f"{main_reason(MAIN_CI, since)}; {main_reason(MAIN, since)}"
    }


async def test_a_red_main_refusal_also_names_a_failing_run_list(harness: Harness) -> None:
    harness.provider.ci = "startup_failure"
    await harness.poll()
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    since = harness.now()
    await harness.poll()
    assert await harness.reasons() == {
        "main_red": f"trunk's latest CI verdict is red: startup_failure {MAIN_SHA[:8]}; "
        f"{main_reason(MAIN, since)}"
    }


@pytest.mark.parametrize(("error", "lines"), [("GitHubUnavailable", 1), ("GitHubServerError", 2)])
async def test_a_kodus_review_that_is_only_not_ready_is_not_repeated(
    harness: Harness, caplog: pytest.LogCaptureFixture, error: str, lines: int
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    cause = {"error": error, "status": None, "endpoint": None}
    since = harness.now()
    for _ in range(2):
        harness.details._log_failure(KODUS_REVIEW, "4", cause, since)  # pyright: ignore[reportPrivateUsage]
        harness.clock.advance(11 * 60)
    assert len(warnings(caplog, KODUS_REVIEW)) == lines


@pytest.mark.parametrize("refusal", [401, 403])
async def test_a_refusal_replaces_the_failure_record(
    harness: Harness, caplog: pytest.LogCaptureFixture, refusal: int
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    await harness.poll()
    harness.provider.faults = {RUNS: refusal}
    await harness.poll()
    row = await harness.row(MAIN)
    assert row.attributes["failing"] is None
    assert row.attributes["refused"]["status"] == refusal
    board = (await harness.board())["github"]
    assert "failing" not in board
    assert [entry["resource"] for entry in board["unreadable"]] == [MAIN]
    assert "failed since" not in json.dumps(await harness.reasons())
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    assert (await harness.row(MAIN)).attributes["failing"]["since"] == harness.now()
    assert len(warnings(caplog, MAIN)) == 2


async def test_a_rate_limit_in_a_failing_streak_keeps_the_record(harness: Harness) -> None:
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    since = harness.now()
    await harness.poll()
    before = (await harness.row(MAIN)).attributes["failing"]
    harness.provider.faults = {RUNS: 429}
    harness.provider.headers = {"Retry-After": "1"}
    await harness.poll()
    limited = await harness.row(MAIN)
    assert limited.attributes["failing"] == before
    assert limited.as_of == harness.now()
    harness.provider.faults = {RUNS: 503}
    harness.provider.headers = {}
    await harness.poll(5)
    assert (await harness.row(MAIN)).attributes["failing"]["since"] == since


async def test_failing_commit_statuses_keep_their_own_record(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.faults = {STATUSES: 502}
    await harness.poll()
    since = harness.now()
    await harness.poll()
    row = await harness.row(COMMIT_STATUSES, SECOND)
    assert row.attributes["failing"]["since"] == since
    assert row.attributes["failing"]["last_seen"] == harness.now()
    assert row.attributes["failing"]["status"] == 502
    assert len(warnings(caplog, COMMIT_STATUSES)) == 1
    assert "failing" not in (await harness.board())["github"]  # the board lists main only
    harness.provider.faults = {STATUSES: 403}
    await harness.poll()
    assert (await harness.row(COMMIT_STATUSES, SECOND)).attributes["failing"] is None
    harness.provider.faults = {}
    await harness.poll()
    assert "failing" not in (await harness.row(COMMIT_STATUSES, SECOND)).attributes


async def test_a_rate_limited_poll_does_not_keep_an_old_failure_on_the_board(
    harness: Harness,
) -> None:
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    await harness.poll()
    assert (await harness.board())["github"]["failing"]
    harness.clock.advance(timedelta(minutes=16).total_seconds())
    harness.provider.faults = {RUNS: 429}
    harness.provider.headers = {"Retry-After": "1"}
    await harness.poll()
    row = await harness.row(MAIN)
    assert row.as_of == harness.now() != row.attributes["failing"]["last_seen"]
    assert "failing" not in (await harness.board())["github"]


async def test_a_failure_nobody_reads_again_ages_off_the_board(harness: Harness) -> None:
    harness.provider.faults = {RUNS: 503}
    await harness.poll()
    await harness.poll()
    assert (await harness.board())["github"]["failing"]
    harness.clock.advance(timedelta(minutes=16).total_seconds())
    assert "failing" not in (await harness.board())["github"]


def test_failing_reads_are_listed_before_the_items_that_would_crowd_them_out() -> None:
    entries = tuple(
        {"resource": name, "since": "2026-11-22T12:00:00.000000Z", "reason": "x" * 80}
        for name in (MAIN_CI, MAIN)
    )
    base = GitHubSummary(0, None)
    github = replace(base, failing=entries)
    items = [
        Item(f"item_{n}", "merge_refusal", str(n), str(n), "clerk", 10, "open", n, None, n, {}, ())
        for n in range(200)
    ]
    full = render_snapshot("demo", 1, items, {}, 600, github=github)
    assert full["left_out"] > 0
    assert full["github"]["failing"] == list(entries)
    # At every budget that lists a lane without them, the lane is still listed with them, and a
    # tight one keeps a read's name and start without its reason.
    lane = Lane("lane_1", "worker", ("w" * 300,), "work")
    shapes: set[tuple[str, ...]] = set()
    for budget in range(100, 600, 2):
        try:
            render_snapshot("demo", 1, [], {}, budget, lane_details=[lane], github=base)
        except LedgerError:
            continue
        board = render_snapshot("demo", 1, [], {}, budget, lane_details=[lane], github=github)
        assert board["lane_details"]
        listed = board["github"].get("failing", [])
        if any("reason" in entry for entry in listed):
            assert len(listed) == 2  # a reason never costs the other read its place
        shapes.update(tuple(sorted(entry)) for entry in board["github"].get("failing", []))
    assert shapes == {("resource", "since"), ("reason", "resource", "since")}


@pytest.mark.parametrize(
    ("code", "name"),
    [(404, "GitHubNotFound"), (500, "GitHubServerError"), (422, "GitHubHTTPError")],
)
async def test_an_http_read_error_carries_its_status_and_path(code: int, name: str) -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(code))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GitHubUnavailable) as failed:
            await GitHubReadClient(API, REPO).get(client, "fixture", "/pulls", {"page": 1})
    found = failed.value
    assert (type(found).__name__, getattr(found, "status"), getattr(found, "endpoint")) == (  # noqa: B009
        name,
        code,
        f"/repos/{REPO}/pulls",
    )
