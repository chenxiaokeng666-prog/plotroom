"""With ``controller_merges`` off, only a merge that went past something is worth a look."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github.commit_statuses import fetch_commit_statuses
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import ConfigError, load_config
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError, format_time
from plotroom.core.github import PULL_REQUESTS, ObservedPull, PullRequest, apply_pull_poll
from plotroom.core.github_projection import (
    CHECKS,
    COMMIT_STATUSES,
    THREADS,
    GitHubRecord,
    GitHubResource,
    apply_resource,
)
from plotroom.core.item_sweep import sweep_settled_items
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import OUTSIDE_GATE_MERGE
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.outside_merge import MERGE_REVIEWED, SWEEP_BATCH, review_merge
from test_github_details import API, FIRST, LATER, NOW, Fixture, status
from test_github_details import REPO as FIXTURE_REPO

REPO = "sample/project"
HEAD = "a" * 40
MERGE_SHA = "b" * 40
MERGED = datetime.fromisoformat("2026-11-30T10:00:00+00:00")
AT = MERGED.timestamp()
AFTER = format_time(MERGED + timedelta(minutes=5))
BEFORE = format_time(MERGED - timedelta(minutes=5))
PULL = PullRequest(
    REPO,
    7,
    "work",
    HEAD,
    REPO,
    "merged",
    AFTER,
    AFTER,
    True,
    2,
    False,
    MERGE_SHA,
    format_time(MERGED),
)


def run(
    identifier: int,
    name: str,
    conclusion: str | None = "success",
    *,
    completed: float | None = -60,
    started: float = -120,
    app: int = 8,
) -> GitHubRecord:
    fields: dict[str, Any] = {
        "id": identifier,
        "name": name,
        "head_sha": HEAD,
        "status": "completed" if conclusion else "in_progress",
    }
    details: dict[str, Any] = {"app_id": app, "started_at": AT + started, "pull_numbers": []}
    if conclusion:
        fields["conclusion"] = conclusion
        assert completed is not None
        details["completed_at"] = AT + completed
    return GitHubRecord(str(identifier), "check_run", fields, details=details)


def checks(*runs: GitHubRecord, as_of: str = AFTER) -> GitHubResource:
    return GitHubResource(runs, as_of=as_of)


def threads(*resolved: bool, as_of: str = AFTER) -> GitHubResource:
    rows = tuple(
        GitHubRecord(str(n), "review_thread", {"id": str(n), "number": 7, "resolved": done})
        for n, done in enumerate(resolved)
    )
    return GitHubResource(rows, attributes={"head_sha": HEAD, "pull_version": 2}, as_of=as_of)


def statuses(*held: tuple[str, str], as_of: str = AFTER) -> GitHubResource:
    rows = tuple(
        GitHubRecord(str(n), "commit_status", {"id": n, "context": c, "state": s, "creator_id": 1})
        for n, (c, s) in enumerate(held, 1)
    )
    return GitHubResource(rows, attributes={"repository": REPO, "head_sha": HEAD}, as_of=as_of)


GREEN = (run(1, "test"), run(2, "Gate"))


@pytest.mark.parametrize(
    ("observed", "policy", "outcome"),
    [
        (checks(*GREEN), GatePolicy(2), "passed"),
        (checks(run(1, "test"), run(2, "Gate", "failure")), GatePolicy(), "checks_failed"),
        (checks(run(1, "test"), run(2, "Gate", completed=30)), GatePolicy(), "checks_unfinished"),
        (checks(run(1, "test"), run(2, "Gate", None)), GatePolicy(), "checks_unfinished"),
        # A job that only started after the merge was not there to be passed over.
        (checks(*GREEN, run(3, "after", None, started=5)), GatePolicy(), "passed"),
        # A rerun that passed before the merge supersedes the failure; one after it does not.
        (checks(run(1, "t", "failure", completed=-90), run(2, "t")), GatePolicy(), "passed"),
        (
            checks(run(1, "t", "failure"), run(2, "t", completed=90, started=10)),
            GatePolicy(),
            "checks_failed",
        ),
        (
            checks(run(1, "t", completed=-90), run(2, "t", None, started=-30)),
            GatePolicy(),
            "checks_unfinished",
        ),
        (checks(*GREEN, run(3, "lint", "failure")), GatePolicy(ignore_checks=("lint",)), "passed"),
        (
            checks(*GREEN, run(3, "extra", "failure")),
            GatePolicy(required_checks=("test", "Gate")),
            "passed",
        ),
        (
            checks(run(1, "test"), run(2, "Gate", "failure")),
            GatePolicy(ignore_checks=("Gate",), required_checks=("Gate",)),
            "checks_failed",
        ),
        (checks(run(1, "test")), GatePolicy(required_checks=("Gate",)), "checks_unfinished"),
        (checks(run(1, "test")), GatePolicy(2), "checks_unfinished"),
        (checks(*GREEN, as_of=BEFORE), GatePolicy(), "unreadable"),
        (None, GatePolicy(), "unreadable"),
    ],
)
def test_a_merge_is_judged_by_its_checks_at_the_merge(
    observed: GitHubResource | None, policy: GatePolicy, outcome: str
) -> None:
    assert review_merge(PULL, observed, statuses(), threads(True), policy).outcome == outcome


@pytest.mark.parametrize(
    ("reported", "outcome"),
    [
        (statuses(("Review", "success")), "passed"),
        (statuses(("Review", "failure")), "checks_failed"),
        (statuses(("Review", "pending")), "checks_unfinished"),
        (statuses(("Review", "success"), as_of=BEFORE), "unreadable"),
    ],
)
def test_a_required_commit_status_is_read_after_the_merge(
    reported: GitHubResource, outcome: str
) -> None:
    policy = GatePolicy(required_checks=("review",))
    assert review_merge(PULL, checks(), reported, threads(), policy).outcome == outcome


def test_an_unresolved_thread_and_unread_threads_are_not_passes() -> None:
    policy = GatePolicy()
    assert review_merge(PULL, checks(*GREEN), statuses(), threads(False), policy).outcome == (
        "threads_unresolved"
    )
    assert review_merge(PULL, checks(*GREEN), statuses(), None, policy).outcome == "unreadable"
    # Every context counts without required_checks, so unread statuses are not "none".
    assert review_merge(PULL, checks(*GREEN), None, threads(True), policy).outcome == "unreadable"


@asynccontextmanager
async def open_ledger(
    directory: Path, clock: FixedClock, policy: GatePolicy
) -> AsyncGenerator[Ledger]:
    store = SqliteStore("demo", directory)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset({"fixture"}), github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=policy,
        live_merge_controller=True,
    )
    ledger.start()
    try:
        await ledger.set_github_error(None)
        yield ledger
    finally:
        await ledger.stop()
        await store.close()


async def merge(ledger: Ledger) -> None:
    for state, sha, merged_at in (("open", None, None), ("merged", MERGE_SHA, format_time(MERGED))):
        observed = ObservedPull(
            7,
            "work",
            HEAD,
            REPO,
            state,  # pyright: ignore[reportArgumentType]
            AFTER,
            "",
            False,
            sha,
            merged_at,
        )
        cursor = await ledger.fetch_cursor(REPO, PULL_REQUESTS)
        await ledger.run(
            "system",
            lambda uow, observed=observed, cursor=cursor: apply_pull_poll(
                uow, REPO, cursor, (observed,), AFTER
            ),
        )


async def read_evidence(ledger: Ledger, *runs: GitHubRecord) -> None:
    for resource, scope, result in (
        (CHECKS, HEAD, checks(*runs)),
        (THREADS, "7", threads()),
        (COMMIT_STATUSES, HEAD, statuses()),
    ):
        await ledger.run(
            "system",
            lambda uow, resource=resource, scope=scope, result=result: apply_resource(
                uow, REPO, resource, scope, result, AFTER
            ),
        )


async def outside_items(ledger: Ledger) -> list[Any]:
    _, rows = await ledger.read_next("orchestrator", 0, 50)
    return [row for row in rows if row.kind == OUTSIDE_GATE_MERGE]


async def reviews(ledger: Ledger) -> list[str]:
    events = await ledger.events_after(0, limit=250)
    return [event.fields["outcome"] for event in events if event.kind == MERGE_REVIEWED]


@pytest.mark.parametrize(
    ("conclusion", "opened"), [("success", []), ("failure", ["checks_failed"])]
)
async def test_an_item_opens_only_for_a_merge_that_passed_over_something(
    tmp_path: Path, conclusion: str, opened: list[str]
) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    async with open_ledger(tmp_path, clock, GatePolicy()) as ledger:
        await merge(ledger)
        assert await outside_items(ledger) == []  # nothing is known until the checks are read
        await read_evidence(ledger, run(1, "Gate", conclusion))
        assert [item.context["checks"] for item in await outside_items(ledger)] == opened
        assert await reviews(ledger) == (opened or ["passed"])


async def test_a_merge_whose_evidence_never_arrives_asks_for_a_look(tmp_path: Path) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    async with open_ledger(tmp_path, clock, GatePolicy()) as ledger:
        await merge(ledger)
        clock.advance(3599)
        await ledger.refresh_merge_controller()
        assert await outside_items(ledger) == []
        clock.advance(2)
        await ledger.refresh_merge_controller()
        [item] = await outside_items(ledger)
        assert item.context["checks"] == "unreadable"


async def test_with_controller_merges_an_outside_merge_opens_at_once(tmp_path: Path) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    async with open_ledger(tmp_path, clock, GatePolicy(controller_merges=True)) as ledger:
        await merge(ledger)
        assert len(await outside_items(ledger)) == 1


async def test_the_tick_closes_an_earlier_item_whose_merge_was_clean(tmp_path: Path) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    policy = GatePolicy()
    async with open_ledger(tmp_path, clock, policy) as ledger:
        await merge(ledger)
        await read_evidence(ledger, run(1, "Gate"))
        context = {"repository": REPO, "number": 7, "head_sha": HEAD, "merge_sha": MERGE_SHA}

        async def sweep(held: GatePolicy) -> int:
            await ledger.run(
                "system", lambda uow: sweep_settled_items(uow, repository=REPO, policy=held)
            )
            return len(await outside_items(ledger))

        await ledger.run(
            "system",
            lambda uow: uow.raise_item(OUTSIDE_GATE_MERGE, "old", "orchestrator", context),
        )
        assert await sweep(replace(policy, controller_merges=True)) == 1
        assert await sweep(replace(policy, required_checks=("absent",))) == 1
        assert await sweep(policy) == 0


async def test_the_orchestrator_acknowledges_a_whole_kind(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock(), GatePolicy()) as ledger:
        for subject in ("one", "two"):
            await ledger.run(
                "system",
                lambda uow, subject=subject: uow.raise_item(
                    OUTSIDE_GATE_MERGE, subject, "orchestrator", {}
                ),
            )
        args = {"kind": OUTSIDE_GATE_MERGE}
        with pytest.raises(LedgerError):
            await ledger.execute("clerk", "ack_kind", "no", args)
        with pytest.raises(LedgerError, match="unknown next item kind"):
            await ledger.execute("orchestrator", "ack_kind", "typo", {"kind": "no_such"})
        ids = [item.id for item in await outside_items(ledger)]
        done = await ledger.execute("orchestrator", "ack_kind", "all", args)
        assert done.result == {"kind": OUTSIDE_GATE_MERGE, "acknowledged": 2, "items": ids}
        assert (await ledger.execute("orchestrator", "ack_kind", "all", args)).result == done.result
        assert await outside_items(ledger) == []


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('required_checks = "test"', "required_checks must be a list"),
        ("wait_for_main_tip = 1", "wait_for_main_tip must be a Boolean"),
    ],
)
def test_the_new_settings_are_checked(tmp_path: Path, line: str, message: str) -> None:
    file = tmp_path / "plotroom.toml"
    file.write_text(f'data_dir = "data"\n[projects.demo.github]\nrepository = "{REPO}"\n{line}\n')
    with pytest.raises(ConfigError, match=message):
        load_config(file, {})


def test_with_a_minimum_the_statuses_must_have_been_read_since_the_merge() -> None:
    policy = GatePolicy(1)
    stale = statuses(("Review", "success"), as_of=BEFORE)
    assert review_merge(PULL, checks(*GREEN), stale, threads(), policy).outcome == "unreadable"
    failed = statuses(("Review", "failure"))
    assert review_merge(PULL, checks(*GREEN), failed, threads(), policy).outcome == "checks_failed"


async def test_a_merge_waiting_to_be_judged_stays_in_the_detail_pass(tmp_path: Path) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    async with open_ledger(tmp_path, clock, GatePolicy()) as ledger:
        await merge(ledger)
        poller = GitHubDetailPoller(
            ledger,
            clock,
            GitHubReadClient("https://api.github.com", REPO),
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        )

        async def targeted() -> bool:
            pull = await ledger.pull_request(REPO, 7)
            assert pull is not None
            await poller._record_pull_attempt(pull, True)  # pyright: ignore[reportPrivateUsage]
            return any(target.number == 7 for target in await ledger.github_pull_targets(REPO))

        assert await targeted()
        await read_evidence(ledger, run(1, "Gate"))
        assert not await targeted()


@pytest.mark.parametrize("reported", [None, statuses(("review", "success"), as_of=BEFORE)])
def test_a_required_name_missing_from_the_checks_waits_for_the_statuses(
    reported: GitHubResource | None,
) -> None:
    policy = GatePolicy(required_checks=("review",))
    assert review_merge(PULL, checks(), reported, threads(), policy).outcome == "unreadable"


def test_a_required_name_is_judged_by_its_check_and_its_status() -> None:
    policy = GatePolicy(required_checks=("test",))
    failed = statuses(("test", "failure"))
    assert review_merge(PULL, checks(*GREEN), failed, threads(), policy).outcome == "checks_failed"


@pytest.mark.parametrize(("last_read", "left"), [(statuses(as_of=BEFORE), 0), (None, 1)])
async def test_the_tick_judges_an_earlier_item_by_the_statuses_as_last_read(
    tmp_path: Path, last_read: GitHubResource | None, left: int
) -> None:
    policy = GatePolicy(2)
    clock = FixedClock(MERGED + timedelta(minutes=5))
    async with open_ledger(tmp_path, clock, policy) as ledger:
        await merge(ledger)
        # An earlier version read the statuses only while the PR was open.
        held = [(CHECKS, HEAD, checks(*GREEN)), (THREADS, "7", threads())]
        if last_read is not None:
            held.append((COMMIT_STATUSES, HEAD, last_read))
        for resource, scope, result in held:
            await ledger.run(
                "system",
                lambda uow, resource=resource, scope=scope, result=result: apply_resource(
                    uow, REPO, resource, scope, result, result.as_of
                ),
            )
        context = {"repository": REPO, "number": 7, "head_sha": HEAD, "merge_sha": MERGE_SHA}
        await ledger.run(
            "system",
            lambda uow: uow.raise_item(OUTSIDE_GATE_MERGE, "old", "orchestrator", context),
        )
        await ledger.run(
            "system", lambda uow: sweep_settled_items(uow, repository=REPO, policy=policy)
        )
        assert len([i for i in await outside_items(ledger) if i.subject_ref == "old"]) == left


def test_the_new_settings_load(tmp_path: Path) -> None:
    file = tmp_path / "plotroom.toml"
    file.write_text(
        f'data_dir = "data"\n[projects.demo.github]\nrepository = "{REPO}"\n'
        'required_checks = ["test", "Gate"]\nwait_for_main_tip = true\n'
    )
    github = load_config(file, {}).github["demo"]
    assert github.merge_gate_policy.required_checks == ("test", "Gate")
    assert github.merge_gate_policy.wait_for_main_tip is True


class Merging(Fixture):
    """PR #4 is seen open, then merged by someone else after its check finished."""

    def __init__(self, conclusion: str) -> None:
        super().__init__()
        self.conclusion = conclusion
        self.merged = False
        self.resolve_last_thread = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{FIXTURE_REPO}")
        if path == f"/commits/{FIRST}/check-runs":
            check = {**status(15, "lint", self.conclusion), "completed_at": NOW}
            return httpx.Response(200, json={"check_runs": [check], "total_count": 1})
        if request.url.path == "/graphql" and b"PullMergeSha" in request.content:
            return httpx.Response(503)  # who merged is not what is judged
        response = super().handle(request)
        if request.url.path == "/graphql":
            payload: dict[str, Any] = response.json()
            for node in payload["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]:
                node["isResolved"] = True
            return httpx.Response(200, json=payload)
        if self.merged and path in ("/pulls", "/pulls/4"):
            body: Any = response.json()
            for pull in body if path == "/pulls" else [body]:
                pull.update(
                    state="closed", merged_at=LATER, updated_at=LATER, merge_commit_sha=MERGE_SHA
                )
            return httpx.Response(200, json=body)
        return response


@pytest.mark.parametrize(
    ("conclusion", "outcome"), [("success", "passed"), ("failure", "checks_failed")]
)
async def test_the_poller_judges_a_merge_made_outside_the_gate(
    tmp_path: Path, conclusion: str, outcome: str
) -> None:
    provider = Merging(conclusion)
    clock = FixedClock(datetime.fromisoformat(LATER) + timedelta(minutes=5))
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(github_repository=FIXTURE_REPO),
        clock,
        github_repository=FIXTURE_REPO,
        merge_gate_policy=GatePolicy(1),
        live_merge_controller=True,
    )
    ledger.start()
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
        assert await reviews(ledger) == [outcome]
        assert len(await outside_items(ledger)) == (outcome != "passed")
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize(
    ("then", "outcome"),
    [("pending", "checks_unfinished"), ("failure", "checks_failed"), ("success", "passed")],
)
def test_a_status_is_judged_as_it_stood_at_the_merge(then: str, outcome: str) -> None:
    # GitHub lists every report, newest first: this success came after the merge.
    rows = tuple(
        GitHubRecord(
            str(n),
            "commit_status",
            {"id": n, "context": "Review", "state": state, "creator_id": 1},
            details={"created_at": AT + offset},
        )
        for n, state, offset in ((2, "success", 30), (1, then, -30))
    )
    attributes = {"repository": REPO, "head_sha": HEAD}
    held = GitHubResource(rows, attributes=attributes, as_of=AFTER)
    assert review_merge(PULL, checks(*GREEN), held, threads(), GatePolicy(1)).outcome == outcome
    late = replace(held, records=rows[:1])
    required = GatePolicy(required_checks=("Review",))
    assert review_merge(PULL, checks(), late, threads(), required).outcome == "checks_unfinished"


async def test_the_status_reader_keeps_when_each_report_was_made() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        row = {
            "id": 1,
            "context": "Review",
            "state": "success",
            "creator": {"id": 1},
            "url": f"https://api.github.com/repos/{REPO}/statuses/{HEAD}",
            "created_at": "2026-11-30T10:00:00Z",
        }
        return httpx.Response(200, json=[row])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient("https://api.github.com", REPO)
        held = await fetch_commit_statuses(api, client, "fixture", HEAD)
    assert held.records[0].details == {"created_at": AT}


async def test_the_tick_judges_a_backlog_a_batch_at_a_time(tmp_path: Path) -> None:
    clock = FixedClock(MERGED + timedelta(minutes=5))
    policy = GatePolicy()
    async with open_ledger(tmp_path, clock, policy) as ledger:
        await merge(ledger)
        await read_evidence(ledger, run(1, "Gate"))
        clean = {"repository": REPO, "number": 7, "head_sha": HEAD, "merge_sha": MERGE_SHA}
        # A full batch that stays open sorts ahead of the clean items behind it.
        held = [(f"a{n:02}", {**clean, "number": 8}) for n in range(SWEEP_BATCH)]
        held += [(f"b{n}", clean) for n in range(3)]
        for subject, context in held:
            await ledger.run(
                "system",
                lambda uow, subject=subject, context=context: uow.raise_item(
                    OUTSIDE_GATE_MERGE, subject, "orchestrator", context
                ),
            )

        async def tick() -> int:
            await ledger.run(
                "system", lambda uow: sweep_settled_items(uow, repository=REPO, policy=policy)
            )
            return len(await outside_items(ledger))

        assert await tick() == SWEEP_BATCH + 3
        assert await tick() == SWEEP_BATCH
        assert await tick() == SWEEP_BATCH
