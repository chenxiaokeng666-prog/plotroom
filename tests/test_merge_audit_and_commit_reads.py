"""The merge gate's commit read, the outside-merge audit and branch updates under a freeze.

Each test states the behavior that should hold. They fail on the code they were written against
and should pass once the defect each one names is fixed.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github.ci import fetch_checks
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.pr_details import fetch_pull_text
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.github.wake import PULL as WAKE_PULL
from plotroom.adapters.github.wake import WakeTarget
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.branch_updates import (
    BRANCH_UPDATE_DECLINED,
    BranchUpdate,
    authorize_branch_update,
)
from plotroom.core.catalog import build_catalog
from plotroom.core.events import NewEvent, format_time
from plotroom.core.ledger import Ledger
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.outside_merge import PENDING_REVIEWS, review_merge
from plotroom.core.unit_of_work import UnitOfWork
from test_branch_updates import HEAD as UPDATE_HEAD
from test_branch_updates import KEY, FixtureWrite, observe, setup
from test_branch_updates import REPO as UPDATE_REPO
from test_github_details import API, FIRST, LATER, MAIN_SHA, NOW
from test_github_details import REPO as FIXTURE_REPO
from test_merge_gate_rule2 import PULL as OPEN_PULL
from test_outside_merge import (
    AFTER,
    HEAD,
    MERGED,
    PULL,
    REPO,
    Merging,
    checks,
    outside_items,
    reviews,
    run,
    statuses,
    threads,
)

# --- The merge gate cannot verify a PR with more than 250 commits ---------------------------


async def test_fetch_pull_text_reads_every_commit_of_a_pr_with_more_than_250_commits() -> None:
    """GitHub's PR commits endpoint stops at 250 commits; the rest must come from elsewhere.

    The mock serves the documented sources: the capped PR commits endpoint, the paginated compare
    from the PR's base to its head, and the repository's List commits walk from the head.
    """
    total = 251
    shas = [f"{index:040x}" for index in range(total - 1)] + [FIRST]
    messages = [f"Refs #{index}" for index in range(total)]
    commits = [
        {
            "sha": sha,
            "commit": {"message": message},
            "parents": [{"sha": shas[index - 1] if index else MAIN_SHA}],
        }
        for index, (sha, message) in enumerate(zip(shas, messages, strict=True))
    ]
    base_commit: dict[str, Any] = {"sha": MAIN_SHA, "commit": {"message": "base"}, "parents": []}
    pull_path = f"/pulls/{OPEN_PULL.number}"

    def page_of(rows: list[dict[str, Any]], request: httpx.Request) -> list[dict[str, Any]]:
        per_page = int(request.url.params.get("per_page", "30"))
        page = int(request.url.params.get("page", "1"))
        return rows[(page - 1) * per_page : page * per_page]

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        path = request.url.path.removeprefix(f"/repos/{FIXTURE_REPO}")
        if path == pull_path:
            return httpx.Response(
                200,
                json={
                    "head": {"sha": FIRST, "ref": OPEN_PULL.branch},
                    "base": {"sha": MAIN_SHA, "ref": "trunk"},
                    "updated_at": NOW,
                    "commits": total,
                    "body": None,
                },
            )
        if path == f"{pull_path}/commits":
            return httpx.Response(200, json=page_of(commits[:250], request))  # GitHub's cap
        if path.startswith("/compare/"):
            base, _, head = path.removeprefix("/compare/").partition("...")
            assert base in (MAIN_SHA, "trunk"), path
            assert head == FIRST, path
            paged = "page" in request.url.params or "per_page" in request.url.params
            listed = page_of(commits, request) if paged else commits[-250:]
            return httpx.Response(
                200,
                json={
                    "status": "ahead",
                    "ahead_by": total,
                    "behind_by": 0,
                    "total_commits": total,
                    "base_commit": base_commit,
                    "merge_base_commit": base_commit,
                    "commits": listed,
                    "files": [],
                },
            )
        if path == "/commits":
            assert request.url.params["sha"] == FIRST
            return httpx.Response(200, json=page_of([*reversed(commits), base_commit], request))
        return httpx.Response(404, json={"message": "Not Found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        observed = await fetch_pull_text(
            GitHubReadClient(API, FIXTURE_REPO), client, "fixture", OPEN_PULL
        )
    assert observed.attributes["commit_count"] == total
    assert observed.attributes["commit_messages"] == messages


@pytest.mark.parametrize("change", ["short", "wrong_head", "base_moved"])
async def test_a_long_prs_commit_read_still_fails_closed(change: str) -> None:
    total = 251
    shas = [f"{index:040x}" for index in range(total - 1)] + [FIRST]
    commits = [{"sha": sha, "commit": {"message": "work"}} for sha in shas]
    if change == "short":
        commits = commits[:-1]
    elif change == "wrong_head":
        commits[-1] = {"sha": "e" * 40, "commit": {"message": "work"}}
    pull_path = f"/pulls/{OPEN_PULL.number}"
    bases = iter([MAIN_SHA, "f" * 40 if change == "base_moved" else MAIN_SHA])

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{FIXTURE_REPO}")
        if path == pull_path:
            return httpx.Response(
                200,
                json={
                    "head": {"sha": FIRST},
                    "base": {"sha": next(bases)},
                    "updated_at": NOW,
                    "commits": total,
                    "body": None,
                },
            )
        assert path.startswith("/compare/"), path
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"commits": commits[(page - 1) * 100 : page * 100]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="commit"):
            await fetch_pull_text(GitHubReadClient(API, FIXTURE_REPO), client, "fixture", OPEN_PULL)


# --- The outside-merge audit can miss a check failure that existed at merge time -------------


def _check_row(conclusion: str, started: float, completed: float) -> dict[str, Any]:
    def at(offset: float) -> str:
        return format_time(MERGED + timedelta(seconds=offset))

    return {
        "id": 3,
        "name": "Test",
        "head_sha": HEAD,
        "status": "completed",
        "conclusion": conclusion,
        "started_at": at(started),
        "completed_at": at(completed),
        "app": {"id": 8, "slug": "other-ci"},
        "check_suite": {"id": 30},
        "pull_requests": [],
    }


@pytest.mark.parametrize(
    "policy", [GatePolicy(), GatePolicy(required_checks=("Test",))], ids=["all", "required"]
)
async def test_outside_merge_audit_judges_a_check_failure_that_a_later_rerun_of_the_same_id_hid(
    policy: GatePolicy,
) -> None:
    """Check Run 3 failed 60 s before the merge; its same ID was then rerun and passed."""
    served = [_check_row("failure", -120, -60)]

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/repos/{REPO}/commits/{HEAD}/check-runs"
        return httpx.Response(200, json={"check_runs": served, "total_count": len(served)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient("https://api.github.com", REPO)
        before = await fetch_checks(api, client, "fixture", HEAD, include_junit=False)
        served[:] = [_check_row("success", 10, 60)]
        after = await fetch_checks(api, client, "fixture", HEAD, before, include_junit=False)
    # The adapter kept the failure it saw at the merge.
    assert after.attributes["prior_failures"]["3"]["fields"]["conclusion"] == "failure"
    review = review_merge(PULL, replace(after, as_of=AFTER), statuses(), threads(True), policy)
    assert review.outcome == "checks_failed", review


async def test_a_same_id_failure_rerun_to_success_before_the_merge_still_passes() -> None:
    served = [_check_row("failure", -120, -60)]

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"check_runs": served, "total_count": len(served)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient("https://api.github.com", REPO)
        before = await fetch_checks(api, client, "fixture", HEAD, include_junit=False)
        served[:] = [_check_row("success", -50, -10)]  # fixed before the merge
        after = await fetch_checks(api, client, "fixture", HEAD, before, include_junit=False)
    review = review_merge(
        PULL, replace(after, as_of=AFTER), statuses(), threads(True), GatePolicy()
    )
    assert review.outcome == "passed", review


# --- The outside-merge audit can count one check twice toward the configured minimum ---------


def test_outside_merge_audit_counts_a_check_and_status_of_the_same_name_once() -> None:
    """The live gate counts ``Test`` and ``test`` as one check (merge_gate._rule_checks)."""
    review = review_merge(
        PULL, checks(run(1, "Test")), statuses(("test", "success")), threads(True), GatePolicy(2)
    )
    assert review.outcome == "checks_unfinished", review


def test_outside_merge_audit_counts_differently_named_checks_apart() -> None:
    review = review_merge(
        PULL, checks(run(1, "Test")), statuses(("lint", "success")), threads(True), GatePolicy(2)
    )
    assert review.outcome == "passed", review


@pytest.mark.parametrize(
    ("ignored", "check_name", "status_name", "outcome"),
    [
        ("Test", "Test", "test", "checks_failed"),  # the gate fails on the status "test"
        ("lint", "Lint", "lint", "passed"),  # the gate ignores the status "lint"
    ],
)
def test_ignored_checks_are_matched_by_their_own_name_as_the_gate_does(
    ignored: str, check_name: str, status_name: str, outcome: str
) -> None:
    review = review_merge(
        PULL,
        checks(run(1, check_name)),
        statuses((status_name, "failure")),
        threads(True),
        GatePolicy(ignore_checks=(ignored,)),
    )
    assert review.outcome == outcome, review


# --- The outside-merge audit can pass a PR with a failed legacy commit status ----------------


class _FailedStatus(Merging):
    """PR #4's check passed before the merge, but its legacy commit status had failed."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{FIXTURE_REPO}")
        if path == f"/commits/{FIRST}/statuses":
            row = {
                "id": 1,
                "context": "Review",
                "state": "failure",
                "creator": {"id": 1},
                "url": f"{API}/repos/{FIXTURE_REPO}/statuses/{FIRST}",
                "created_at": NOW,  # before the merge at LATER
            }
            return httpx.Response(200, json=[row])
        return super().handle(request)


async def _ledger(
    tmp_path: Path, clock: FixedClock, policy: GatePolicy
) -> tuple[SqliteStore, Ledger]:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(github_repository=FIXTURE_REPO),
        clock,
        github_repository=FIXTURE_REPO,
        merge_gate_policy=policy,
        live_merge_controller=True,
    )
    ledger.start()
    return store, ledger


async def _close(store: SqliteStore, ledger: Ledger) -> None:
    await ledger.stop()
    await store.close()


async def test_outside_merge_audit_does_not_pass_a_merge_over_a_failed_legacy_status(
    tmp_path: Path,
) -> None:
    """No ``min_checks`` or ``required_checks``: every check at the merge counts, statuses too."""
    provider = _FailedStatus("success")
    clock = FixedClock(datetime.fromisoformat(LATER) + timedelta(minutes=5))
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    store, ledger = await _ledger(tmp_path, clock, GatePolicy())
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handle)) as client:
            pulls = GitHubPoller(
                ledger, clock, FIXTURE_REPO, credential, PullRequestFetcher(API, FIXTURE_REPO), 1
            )
            details = GitHubDetailPoller(
                ledger, clock, GitHubReadClient(API, FIXTURE_REPO), credential
            )
            await pulls.poll(client)
            await details.poll(client)
            provider.merged = True
            clock.advance(60)
            await pulls.poll(client)
            await details.poll(client)
        assert await reviews(ledger) == ["checks_failed"]
        assert len(await outside_items(ledger)) == 1
    finally:
        await _close(store, ledger)


# --- A deploy freeze can strand a fixture branch update after unfreeze -----------------------


async def test_a_branch_update_declined_by_a_freeze_is_sent_after_unfreeze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = FixtureWrite()
    store, ledger, runtime = await setup(tmp_path, FixedClock(), port)  # three attempts
    original = ledger.run
    frozen = False

    async def freeze_after_authorization[T](
        role: str, work: Callable[[UnitOfWork], Awaitable[T]]
    ) -> T:
        nonlocal frozen
        result = await original(role, work)
        result_type = type(result)
        if not frozen and result_type is tuple:
            frozen = True
            await ledger.execute("orchestrator", "freeze", "freeze", {"reason": "fixture"})
        return result

    try:
        await observe(ledger)
        assert await runtime.stage_branch_update(7)
        monkeypatch.setattr(ledger, "run", freeze_after_authorization)
        assert await runtime.run_one_action()
        assert frozen
        assert port.calls == []
        declined = [
            event.fields
            for event in await ledger.events_after(0, limit=250)
            if event.kind == BRANCH_UPDATE_DECLINED
        ]
        assert declined == [{"sent": False}]
        await ledger.execute("orchestrator", "unfreeze", "unfreeze", {})
        rounds = [await runtime.run_one_action() for _ in range(3)]
        pending = await ledger.pending_action()
        assert port.calls == [KEY], (
            f"no update was sent after unfreeze; rounds: {rounds}; receipt lookups: "
            f"{port.lookups}; action still pending: {pending is not None}"
        )
    finally:
        await ledger.stop()
        await store.close()


async def test_evidence_sent_once_is_never_authorized_again(tmp_path: Path) -> None:
    """An unsent decline allows a retry; once a retry is sent, that evidence never is again."""
    store, ledger, runtime = await setup(tmp_path, FixedClock(), FixtureWrite())
    try:
        await observe(ledger)
        assert await runtime.stage_branch_update(7)
        update = BranchUpdate(UPDATE_REPO, 7, "work", UPDATE_HEAD, "c" * 40)

        async def authorize(*, after_unsent: bool) -> str | None:
            action = await ledger.pending_action()
            assert action is not None

            async def work(uow: UnitOfWork) -> str | None:
                result = await authorize_branch_update(
                    uow, action, update, calls_before=0, after_unsent=after_unsent
                )
                return None if result is None else result[1].upstream_id

            return await ledger.run("system", work)

        async def decline(key: str, sent: bool) -> None:
            await ledger.run(
                "system",
                lambda uow: uow.append(
                    NewEvent("core", BRANCH_UPDATE_DECLINED, key, {"sent": sent})
                ),
            )

        first = await authorize(after_unsent=False)
        assert first is not None
        await decline(first, False)
        retry = await authorize(after_unsent=True)
        assert retry is not None
        assert retry != first
        await decline(retry, True)
        for after_unsent in (False, True):
            assert await authorize(after_unsent=after_unsent) is None
    finally:
        await ledger.stop()
        await store.close()


# --- A merge webhook leaves the outside-merge audit waiting for the scheduled poll -----------


class _Recording(Merging):
    """Every path read, including the ones ``Merging`` answers before ``Fixture`` records them."""

    def __init__(self, conclusion: str) -> None:
        super().__init__(conclusion)
        self.seen: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request.url.path.removeprefix(f"/repos/{FIXTURE_REPO}"))
        return super().handle(request)


async def test_a_merge_webhook_read_judges_the_merge_without_waiting_for_the_poll(
    tmp_path: Path,
) -> None:
    """A ``pull_request`` delivery reads the PR's details "as a scheduled pass would"."""
    provider = _Recording("success")
    # Start before the merge, so the statuses read while the PR was open predate it.
    clock = FixedClock(datetime.fromisoformat(NOW))
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    store, ledger = await _ledger(tmp_path, clock, GatePolicy(1))
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider.handle)) as client:
            pulls = GitHubPoller(
                ledger, clock, FIXTURE_REPO, credential, PullRequestFetcher(API, FIXTURE_REPO), 1
            )
            details = GitHubDetailPoller(
                ledger, clock, GitHubReadClient(API, FIXTURE_REPO), credential
            )
            await pulls.poll(client)
            await details.poll(client)
            provider.merged = True
            clock.advance(60)
            provider.seen.clear()
            assert await details.forced_poll(client, {WakeTarget(WAKE_PULL, "4")})
            pending = await ledger.fetch_cursor(FIXTURE_REPO, PENDING_REVIEWS)
        # The delivery refreshed the merged PR's checks, so only the statuses can be missing.
        assert f"/commits/{FIRST}/check-runs" in provider.seen
        assert await reviews(ledger) == ["passed"], (
            f"statuses read: {f'/commits/{FIRST}/statuses' in provider.seen}; "
            f"still pending: {pending and pending.watermark}"
        )
    finally:
        await _close(store, ledger)
