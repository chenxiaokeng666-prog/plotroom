"""A refused GitHub read names the resource and the HTTP status instead of hiding as a failure."""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock, commit_status_evidence
from plotroom.adapters.github import (
    GitHubPoller,
    GitHubRefused,
    GitHubUnavailable,
    LocalGitHubCredential,
    PullRequestFetcher,
)
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import GitHubSummary, PullRequest
from plotroom.core.github_projection import CHECKS, COMMIT_STATUSES, GitHubRecord, GitHubResource
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import GatePolicy, GateSnapshot, evaluate_gate
from plotroom.core.snapshot import estimate_tokens, render_snapshot
from test_github_details import API, FIRST, MAIN_SHA, REPO, SECOND, Fixture

CHECKS_PATH = f"/repos/{REPO}/commits/{FIRST}/check-runs"
STATUSES_PATH = f"/repos/{REPO}/commits/{FIRST}/statuses"
CHECKS_REASON = "the credential cannot read the check runs (HTTP 403)"


@dataclass
class Provider:
    """Answers the detail poller's reads, refusing the ones a test selects."""

    fixture: Fixture = field(default_factory=Fixture)
    checks: int = 200
    statuses: int = 200
    headers: dict[str, str] = field(default_factory=lambda: dict[str, str]())

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for suffix, code in (("/check-runs", self.checks), ("/statuses", self.statuses)):
            if path.endswith(suffix) and code != 200:
                return httpx.Response(
                    code,
                    headers=self.headers,
                    json={"message": "Resource not accessible by personal access token"},
                )
        return self.fixture.handle(request)


@dataclass
class Harness:
    ledger: Ledger
    clock: FixedClock
    provider: Provider
    pulls: GitHubPoller
    details: GitHubDetailPoller
    client: httpx.AsyncClient

    async def poll(self) -> None:
        # Step the clock so the detail poller never sees a cooldown from the previous round.
        self.clock.advance(1)
        await self.pulls.poll(self.client)
        await self.details.poll(self.client)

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

    async def gate_reasons(self) -> dict[str, str]:
        verdict = await self.ledger.merge_gate("clerk", 4)
        return {reason.code: reason.detail for reason in verdict.reasons}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    provider = Provider()
    provider.fixture.step = 1
    clock = FixedClock()
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(),
        clock,
        github_repository=REPO,
        merge_gate_policy=GatePolicy(1),
    )
    ledger.start()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    pulls = GitHubPoller(ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1)
    details = GitHubDetailPoller(ledger, clock, GitHubReadClient(API, REPO), credential)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handle)) as client:
            yield Harness(ledger, clock, provider, pulls, details, client)
    finally:
        await ledger.stop()
        await store.close()


def facts(record: logging.LogRecord) -> tuple[Any, Any, Any]:
    extra: dict[str, Any] = vars(record)
    return extra["resource"], extra["endpoint"], extra["status"]


def refusals(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if "refused a read" in record.getMessage()]


async def test_refused_checks_are_recorded_logged_once_and_surfaced(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.checks = 403
    await harness.poll()

    # The default branch head is read first; the same refusal on the PR head is not logged again.
    [record] = refusals(caplog)
    assert facts(record) == (
        CHECKS,
        f"/repos/{REPO}/commits/{MAIN_SHA}/check-runs",
        403,
    )
    assert "Bearer" not in caplog.text
    assert "Resource not accessible" not in caplog.text
    checks = await harness.ledger.github_resource(REPO, CHECKS, FIRST)
    assert checks is not None
    assert not checks.complete
    assert checks.attributes["refused"] == {"status": 403, "endpoint": CHECKS_PATH}

    github = (await harness.board())["github"]
    assert github["available"] is True
    assert github["unreadable"] == [{"resource": CHECKS, "status": 403, "reason": CHECKS_REASON}]
    assert await harness.gate_reasons() == {"checks_unreadable": CHECKS_REASON}
    # Other resources still refreshed.
    assert await harness.ledger.github_resource(REPO, "main_runs", "") is not None


async def test_a_standing_refusal_logs_once_across_polls_and_a_new_head(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.checks = 403
    await harness.poll()
    await harness.poll()
    harness.provider.fixture.step = 2
    await harness.poll()

    assert (await harness.ledger.github_resource(REPO, CHECKS, SECOND)) is not None
    assert len(refusals(caplog)) == 1


async def test_a_changed_refusal_updates_the_record_and_warns_again(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.checks = 403
    await harness.poll()
    harness.provider.checks = 401
    await harness.poll()

    first, second = refusals(caplog)
    assert (facts(first)[2], facts(second)[2]) == (403, 401)
    checks = await harness.ledger.github_resource(REPO, CHECKS, FIRST)
    assert checks is not None
    assert checks.attributes["refused"] == {"status": 401, "endpoint": CHECKS_PATH}
    [entry] = (await harness.board())["github"]["unreadable"]
    assert entry["status"] == 401

    # A failure that is not a refusal replaces the recorded refusal.
    harness.provider.checks = 500
    await harness.poll()
    checks = await harness.ledger.github_resource(REPO, CHECKS, FIRST)
    assert checks is not None
    assert not checks.complete
    assert checks.attributes["refused"] is None
    assert "unreadable" not in (await harness.board())["github"]
    assert await harness.gate_reasons() == {"checks_unreadable": "could not read the checks"}
    assert len(refusals(caplog)) == 2


async def test_granting_access_clears_the_refusal_and_its_log_state(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.checks = 403
    await harness.poll()
    harness.provider.checks = 200
    await harness.poll()

    checks = await harness.ledger.github_resource(REPO, CHECKS, FIRST)
    assert checks is not None
    assert checks.complete
    assert "refused" not in checks.attributes
    assert "unreadable" not in (await harness.board())["github"]
    assert "checks_unreadable" not in await harness.gate_reasons()

    harness.provider.checks = 403
    await harness.poll()
    assert len(refusals(caplog)) == 2


async def test_refused_commit_statuses_say_so_in_the_gate(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.statuses = 403
    await harness.poll()

    [record] = refusals(caplog)
    assert facts(record) == (
        COMMIT_STATUSES,
        STATUSES_PATH,
        403,
    )
    reason = "the credential cannot read the commit statuses (HTTP 403)"
    assert (await harness.board())["github"]["unreadable"] == [
        {"resource": COMMIT_STATUSES, "status": 403, "reason": reason}
    ]
    assert (await harness.gate_reasons())["commit_statuses_unreadable"] == reason

    harness.provider.statuses = 200
    await harness.poll()
    assert "unreadable" not in (await harness.board())["github"]


async def test_a_rate_limit_is_not_a_refusal(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="plotroom.github")
    harness.provider.checks = 403
    harness.provider.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"}
    await harness.poll()

    assert not refusals(caplog)
    # The rate limit stops the poll at the first read, the default branch head.
    checks = await harness.ledger.github_resource(REPO, CHECKS, MAIN_SHA)
    assert checks is not None
    assert not checks.complete
    assert "refused" not in checks.attributes
    assert "unreadable" not in (await harness.board())["github"]


async def test_a_read_raises_a_refusal_for_401_and_403_only() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(int(request.url.params["code"]))

    api = GitHubReadClient(API, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        for code in (401, 403):
            with pytest.raises(GitHubRefused) as refused:
                await api.get(client, "fixture", "/pulls", {"code": code})
            assert (refused.value.status, refused.value.endpoint) == (code, f"/repos/{REPO}/pulls")
        for code in (404, 500):
            with pytest.raises(GitHubUnavailable) as failed:
                await api.get(client, "fixture", "/pulls", {"code": code})
            assert not isinstance(failed.value, GitHubRefused)


NOW = datetime(2026, 11, 23, 12, tzinfo=UTC)
AS_OF = format_time(NOW - timedelta(seconds=10))
HEAD = "1" * 40
PULL = PullRequest(REPO, 4, "branch", HEAD, REPO, "open", AS_OF, AS_OF, True, 1)
PASSING = GitHubRecord(
    "1",
    "check_run",
    {"id": 1, "name": "lint", "head_sha": HEAD, "status": "completed", "conclusion": "success"},
)


def refused(status: int, *, as_of: str = AS_OF) -> GitHubResource:
    return GitHubResource(
        (),
        complete=False,
        attributes={"refused": {"status": status, "endpoint": "/x"}},
        as_of=as_of,
    )


@pytest.mark.parametrize("status", [401, 403])
def test_gate_reasons_name_the_unreadable_resource(status: int) -> None:
    snapshot = GateSnapshot(PULL, refused(status))
    [checks_reason, *_] = evaluate_gate(snapshot, GatePolicy(1), NOW).reasons
    assert checks_reason.code == "checks_unreadable"
    assert checks_reason.detail == f"the credential cannot read the check runs (HTTP {status})"

    readable = GitHubResource((PASSING,), as_of=AS_OF)
    snapshot = GateSnapshot(PULL, readable, commit_statuses=refused(status))
    [statuses_reason, *_] = evaluate_gate(snapshot, GatePolicy(1), NOW).reasons
    assert statuses_reason.code == "commit_statuses_unreadable"
    assert statuses_reason.detail == (
        f"the credential cannot read the commit statuses (HTTP {status})"
    )


def test_gate_keeps_its_plain_messages_without_a_recorded_refusal() -> None:
    plain = GitHubResource((), complete=False, as_of=AS_OF)
    [reason, *_] = evaluate_gate(GateSnapshot(PULL, plain), GatePolicy(1), NOW).reasons
    assert reason.detail == "could not read the checks"
    readable = GitHubResource((PASSING,), as_of=AS_OF)
    snapshot = GateSnapshot(PULL, readable, commit_statuses=plain)
    [reason, *_] = evaluate_gate(snapshot, GatePolicy(1), NOW).reasons
    assert reason.detail == "could not read the commit statuses"
    # A complete statuses resource is judged on its own evidence, whatever it carries.
    stale = replace(
        commit_status_evidence(REPO, HEAD, AS_OF), attributes={"refused": {"status": 403}}
    )
    [reason, *_] = evaluate_gate(
        GateSnapshot(PULL, readable, commit_statuses=stale), GatePolicy(1), NOW
    ).reasons
    assert reason.detail == "could not read the commit statuses"


async def test_snapshot_lists_a_bounded_deduplicated_newest_first_unreadable_summary(
    tmp_path: Path,
) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(),
        FixedClock(),
        github_repository=REPO,
        merge_gate_policy=GatePolicy(1),
    )
    ledger.start()
    try:
        async with store.transaction() as tx:
            for index in range(30):
                stamp = format_time(NOW - timedelta(minutes=30 - index))
                await tx.save_github_resource(
                    REPO,
                    f"resource_{index:02}",
                    "",
                    replace(refused(403, as_of=stamp), generation=1),
                )
            # The same resource and status on many scopes is one entry.
            for scope in ("a", "b", "c"):
                await tx.save_github_resource(REPO, CHECKS, scope, refused(403, as_of=AS_OF))
            # A refusal that a newer read of the same resource superseded is not listed.
            await tx.save_github_resource(
                REPO, "superseded", "old", refused(403, as_of="2026-11-23T10:00:00Z")
            )
            await tx.save_github_resource(
                REPO, "superseded", "new", GitHubResource((), as_of="2026-11-23T10:05:00Z")
            )
        (cursor, items, lanes, details), github, *_ = await ledger.snapshot_observation("clerk")
        assert isinstance(github, GitHubSummary)
        assert len(github.unreadable) == 8
        assert github.unreadable[0]["resource"] == CHECKS
        assert [entry["resource"] for entry in github.unreadable[1:]] == [
            f"resource_{index:02}" for index in range(29, 22, -1)
        ]
        assert "superseded" not in {entry["resource"] for entry in github.unreadable}

        for budget in (400, 200, 120):
            board = render_snapshot(
                "demo", cursor, items, lanes, budget, lane_details=details, github=github
            )
            assert estimate_tokens(json.dumps(board, indent=2)) <= budget
            listed = board["github"].get("unreadable", [])
            assert len(listed) <= 8
        full = render_snapshot("demo", cursor, items, lanes, 4000, github=github)
        assert len(full["github"]["unreadable"]) == 8
    finally:
        await ledger.stop()
        await store.close()
