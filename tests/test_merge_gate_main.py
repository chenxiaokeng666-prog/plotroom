"""Clerk Rule 3 over the configured workflow and current label provenance."""

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock, commit_status_evidence
from plotroom.adapters.github import GitHubUnavailable, LocalGitHubCredential
from plotroom.adapters.github.ci import fetch_main, fetch_main_ci
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.pr_details import fetch_labels
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import ConfigError, load_config
from plotroom.core import merge_gate
from plotroom.core.catalog import build_catalog
from plotroom.core.events import NewEvent, format_time
from plotroom.core.github_projection import (
    LABELS,
    MAIN,
    MAIN_CI,
    TIP_FIRST_SEEN,
    TIP_HAS_RUN,
    TIP_UNFINISHED,
    GitHubRecord,
    GitHubResource,
)
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import MAIN_FLAKE_EVENT
from plotroom.core.merge_gate import GatePolicy, GateSnapshot, determine_main_verdict, evaluate_gate
from test_github_details import API, MAIN_SHA, NOW, REPO, Fixture, status
from test_merge_gate_rule2 import CHECK, EMPTY_THREADS, PULL

WORKFLOW = "ci.yml"
FIX = "main-fix"
CHECKED_AT = datetime.fromisoformat(NOW)
POLICY = GatePolicy(1, ci_workflow=WORKFLOW, fix_label=FIX, authorized_label_logins=("editor",))
OTHER_SHA = "f" * 40
BRANCH = "trunk"


def run(identifier: int, conclusion: str | None, sha: str = MAIN_SHA) -> dict[str, Any]:
    return {
        **status(identifier, "Python CI", conclusion),
        "head_sha": sha,
        "head_branch": BRANCH,
        "run_attempt": 1,
        "created_at": NOW,
        "workflow_id": 123,
        "event": "push",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
    }


def record(
    identifier: int,
    conclusion: str,
    *jobs: dict[str, Any],
    sha: str = MAIN_SHA,
    jobs_complete: bool = True,
) -> GitHubRecord:
    return GitHubRecord(
        f"{identifier}/1",
        "workflow_run",
        {**run(identifier, conclusion, sha), "jobs": list(jobs)},
        details={"workflow_id": 123, "jobs_complete": jobs_complete},
    )


def main(*runs: GitHubRecord) -> GitHubResource:
    return GitHubResource(
        runs, as_of=NOW, attributes={"branch": BRANCH, "head_sha": MAIN_SHA, "workflow": WORKFLOW}
    )


def job(identifier: int, conclusion: str) -> dict[str, Any]:
    return {
        **status(identifier + 100, f"test {identifier}", conclusion),
        "check_run_id": identifier,
    }


def unverified(identifier: int) -> str:
    return f"the tip has no completed CI verdict (run {identifier} canceled, {MAIN_SHA[:8]})"


@pytest.mark.parametrize(
    ("history", "proven", "expected"),
    [
        ((record(4, "success", jobs_complete=False),), (), ("green", "success " + MAIN_SHA[:8])),
        ((record(4, "startup_failure"),), (), ("red", "startup_failure " + MAIN_SHA[:8])),
        ((record(4, "failure", job(31, "timed_out")),), (), ("red", "failure " + MAIN_SHA[:8])),
        (
            (record(4, "failure", jobs_complete=False), record(3, "success")),
            (),
            ("unreadable", f"the jobs of run 4 could not be read ({MAIN_SHA[:8]})"),
        ),
        (
            (record(4, "failure", status(31, "pending test", None)), record(3, "success")),
            (),
            ("unreadable", f"the jobs of run 4 could not be read ({MAIN_SHA[:8]})"),
        ),
        (
            (record(4, "failure", job(31, "unknown")), record(3, "success")),
            (),
            ("unreadable", f"the jobs of run 4 could not be read ({MAIN_SHA[:8]})"),
        ),
        (
            (
                record(6, "cancelled"),
                record(5, "skipped"),
                record(4, "failure", job(31, "cancelled")),
                record(3, "success", sha=OTHER_SHA),
            ),
            (),
            ("none", unverified(6)),
        ),
        ((record(4, "failure"),), (), ("none", "no completed CI run with a verdict")),
        (
            (record(4, "failure", job(31, "failure")), record(3, "success", sha=OTHER_SHA)),
            ((MAIN_SHA, 31),),
            ("green", "success " + OTHER_SHA[:8]),
        ),
        (
            (record(4, "failure", job(31, "failure"), job(32, "timed_out")), record(3, "success")),
            ((MAIN_SHA, 31), (OTHER_SHA, 32)),
            ("red", "failure " + MAIN_SHA[:8]),
        ),
        (
            (record(4, "failure", status(31, "missing check link", "failure")),),
            ((MAIN_SHA, 31),),
            ("red", "failure " + MAIN_SHA[:8]),
        ),
        (
            (*(record(number, "cancelled") for number in range(31, 1, -1)), record(1, "success")),
            (),
            ("none", unverified(31)),
        ),
        (
            (
                *(record(number, "cancelled", sha=OTHER_SHA) for number in range(31, 1, -1)),
                record(1, "success"),
            ),
            (),
            ("none", "no completed CI run with a verdict"),
        ),
        # A canceled run of the tip counts its failed jobs, cut off or not.
        (
            (record(6, "cancelled", job(31, "failure")), record(3, "success", sha=OTHER_SHA)),
            (),
            ("red", "cancelled " + MAIN_SHA[:8]),
        ),
        (
            (
                record(6, "cancelled", job(31, "failure"), status(32, "still running", None)),
                record(3, "success", sha=OTHER_SHA),
            ),
            (),
            ("red", "cancelled " + MAIN_SHA[:8]),
        ),
        (
            (record(6, "cancelled", job(31, "failure")), record(3, "success", sha=OTHER_SHA)),
            ((MAIN_SHA, 31),),
            ("none", unverified(6)),
        ),
        (
            (record(6, "cancelled", jobs_complete=False), record(3, "success")),
            (),
            ("unreadable", f"the jobs of run 6 could not be read ({MAIN_SHA[:8]})"),
        ),
        # A tip with no completed verdict is not green from an older commit; red stays red.
        (
            (record(6, "cancelled"), record(3, "success", sha=OTHER_SHA)),
            (),
            ("none", unverified(6)),
        ),
        (
            (record(6, "cancelled"), record(3, "failure", job(31, "failure"), sha=OTHER_SHA)),
            (),
            ("red", f"failure {OTHER_SHA[:8]}; {unverified(6)}"),
        ),
        (
            (record(6, "cancelled"), record(3, "success")),
            (),
            ("green", "success " + MAIN_SHA[:8]),
        ),
        # Cancellations of older commits stay ignored, whatever their jobs say.
        (
            (record(6, "success"), record(5, "cancelled", job(31, "failure"), sha=OTHER_SHA)),
            (),
            ("green", "success " + MAIN_SHA[:8]),
        ),
        (
            (
                record(6, "cancelled", job(31, "failure"), sha=OTHER_SHA),
                record(3, "success", sha=OTHER_SHA),
            ),
            (),
            ("green", "success " + OTHER_SHA[:8]),
        ),
        # A tip run that finished some other way keeps its meaning; a skipped one says nothing.
        (
            (
                record(7, "cancelled"),
                record(6, "failure", job(31, "failure")),
                record(3, "success", sha=OTHER_SHA),
            ),
            ((MAIN_SHA, 31),),
            ("green", "success " + OTHER_SHA[:8]),
        ),
        (
            (record(6, "skipped"), record(3, "success", sha=OTHER_SHA)),
            (),
            ("green", "success " + OTHER_SHA[:8]),
        ),
    ],
)
def test_main_verdict_matches_clerk_window_and_complete_flake_evidence(
    history: tuple[GitHubRecord, ...],
    proven: tuple[tuple[str, int], ...],
    expected: tuple[str, str],
) -> None:
    snapshot = GateSnapshot(None, None, main_ci=main(*history), main_flakes=frozenset(proven))
    verdict = determine_main_verdict(snapshot, POLICY, CHECKED_AT)
    assert (verdict.kind, verdict.detail, verdict.branch, verdict.head_sha) == (
        *expected,
        BRANCH,
        MAIN_SHA,
    )


@pytest.mark.parametrize(
    ("history", "run_id"),
    [
        ((record(6, "cancelled"), record(3, "success", sha=OTHER_SHA)), 6),
        ((record(6, "cancelled"), record(3, "startup_failure", sha=OTHER_SHA)), 6),
        ((record(7, "cancelled"), record(6, "cancelled")), 7),
        ((record(6, "cancelled"), record(3, "success")), None),
        ((record(7, "cancelled"), record(6, "cancelled", job(31, "failure"))), None),
        ((record(6, "success"),), None),
    ],
)
def test_the_verdict_carries_the_tip_run_that_left_the_tip_unverified(
    history: tuple[GitHubRecord, ...], run_id: int | None
) -> None:
    verdict = determine_main_verdict(
        GateSnapshot(None, None, main_ci=main(*history)), POLICY, CHECKED_AT
    )
    carried = getattr(verdict, "unverified")  # noqa: B009
    assert (None if carried is None else carried.fields["id"]) == run_id


def test_a_cut_off_canceled_run_still_offers_its_failed_jobs_to_the_flake_rules() -> None:
    cut = record(6, "cancelled", job(31, "failure"), status(32, "still running", None))
    assert merge_gate.failed_main_jobs(cut) == (31,)
    failed = record(6, "failure", job(31, "failure"), status(32, "still running", None))
    assert merge_gate.failed_main_jobs(failed) is None


async def test_jobs_are_read_for_a_canceled_tip_run_and_not_for_an_older_one() -> None:
    calls: list[str] = []
    running = True

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        calls.append(path)
        if path == f"/actions/workflows/{WORKFLOW}/runs":
            runs = [run(6, "cancelled"), run(5, "cancelled", OTHER_SHA), run(4, "success")]
            return httpx.Response(200, json={"total_count": 3, "workflow_runs": runs})
        assert path == "/actions/runs/6/attempts/1/jobs"
        jobs = [status(61, "lint", "failure"), status(62, "test", None if running else "cancelled")]
        return httpx.Response(200, json={"total_count": 2, "jobs": jobs})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)

        async def read(previous: GitHubResource | None) -> tuple[GitHubResource, int]:
            calls.clear()
            observed = await fetch_main_ci(api, client, "fixture", WORKFLOW, previous, main())
            return observed, sum(path.endswith("/jobs") for path in calls)

        first, jobs_read = await read(None)
        assert jobs_read == 1
        assert first.records[0].details["jobs_complete"] is True
        verdict = determine_main_verdict(
            GateSnapshot(None, None, main_ci=replace(first, as_of=NOW)), POLICY, CHECKED_AT
        )
        assert verdict.kind == "red"
        running = False
        second, jobs_read = await read(first)  # a job was unfinished: read again
        assert jobs_read == 1
        third, jobs_read = await read(second)  # every job finished: the kept list serves
        assert jobs_read == 0
        assert third == second


@pytest.mark.parametrize("down", [False, True])
async def test_a_job_list_that_stays_unfinished_is_not_read_every_poll(down: bool) -> None:
    reads: list[int] = []
    poll = 0

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/actions/workflows/{WORKFLOW}/runs"):
            return httpx.Response(
                200, json={"total_count": 1, "workflow_runs": [run(6, "cancelled")]}
            )
        reads.append(poll)
        if down and poll:
            return httpx.Response(503)
        jobs = [status(61, "lint", "failure"), status(62, "test", None)]
        return httpx.Response(200, json={"total_count": 2, "jobs": jobs})

    observed: GitHubResource | None = None
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        for cycle in range(12):
            poll = cycle
            observed = await fetch_main_ci(api, client, "fixture", WORKFLOW, observed, main())
            snapshot = GateSnapshot(None, None, main_ci=replace(observed, as_of=NOW))
            assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "red"
    # Read, read again at once, then every fifth poll.
    assert reads == [0, 1, 6, 11]


async def test_a_failed_reread_keeps_what_a_cut_off_run_had_already_failed() -> None:
    down = False

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/actions/workflows/{WORKFLOW}/runs"):
            return httpx.Response(
                200, json={"total_count": 1, "workflow_runs": [run(6, "cancelled")]}
            )
        if down:
            return httpx.Response(503)
        jobs = [status(61, "lint", "failure"), status(62, "test", None)]
        return httpx.Response(200, json={"total_count": 2, "jobs": jobs})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        first = await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
        down = True
        second = await fetch_main_ci(api, client, "fixture", WORKFLOW, first, main())
    assert second.records[0].fields == first.records[0].fields
    snapshot = GateSnapshot(None, None, main_ci=replace(second, as_of=NOW))
    assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "red"


@pytest.mark.parametrize(
    "history",
    [
        None,
        replace(main(record(1, "success")), complete=False),
        replace(main(record(1, "success")), attributes={"workflow": "unrelated.yml"}),
        replace(main(record(1, "success")), as_of="2026-11-22T11:50:00Z"),
    ],
)
def test_incomplete_stale_or_other_workflow_does_not_clear_main(
    history: GitHubResource | None,
) -> None:
    result = determine_main_verdict(GateSnapshot(None, None, main_ci=history), POLICY, CHECKED_AT)
    assert (result.kind, result.detail) == ("unreadable", "could not list the CI runs")


@pytest.mark.parametrize(
    ("login", "actor_type", "active", "expected"),
    [
        ("Editor", "User", True, 42),
        ("builder", "User", True, None),
        ("editor", "Bot", True, None),
        ("editor", None, True, None),
        ("editor", "User", False, None),
    ],
)
async def test_only_a_current_configured_human_label_can_waive_red(
    monkeypatch: pytest.MonkeyPatch,
    login: str,
    actor_type: str | None,
    active: bool,
    expected: int | None,
) -> None:
    monkeypatch.setattr(merge_gate, "GATE_RULES", merge_gate.GATE_RULES[:3])

    def respond(request: httpx.Request) -> httpx.Response:
        def event(identifier: int, action: str, actor: dict[str, Any]) -> dict[str, Any]:
            return {"id": identifier, "event": action, "actor": actor, "label": {"name": FIX}}

        prefix = f"/repos/{REPO}/issues/4/"
        path = request.url.path.removeprefix(prefix)
        assert request.method == "GET"
        if request.url.path.endswith("/pulls/4"):
            return httpx.Response(
                200, json={"head": {"sha": PULL.head_sha}, "updated_at": PULL.updated_at}
            )
        if path == "labels":
            return httpx.Response(200, json=[{"name": FIX}] if active else [])
        assert path == "events"
        old_actor = {"login": "editor", "type": "User"}
        return httpx.Response(
            200,
            json=[
                event(40, "labeled", old_actor),
                event(41, "unlabeled", old_actor),
                event(42, "labeled", {"login": login, "type": actor_type}),
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        labels = await fetch_labels(GitHubReadClient(API, REPO), client, "fixture", PULL)
    labels = replace(labels, as_of=NOW)
    snapshot = GateSnapshot(
        PULL,
        GitHubResource((CHECK,), as_of=NOW),
        commit_statuses=commit_status_evidence(REPO, PULL.head_sha, NOW),
        threads=EMPTY_THREADS,
        labels=labels,
        main_ci=main(record(3, "startup_failure")),
    )
    assert merge_gate.authorized_label(snapshot, POLICY, CHECKED_AT, FIX) == expected
    decision = evaluate_gate(snapshot, POLICY, CHECKED_AT)
    assert (decision.verdict, decision.exit_class) == (("MERGE", 0) if expected else ("REFUSE", 5))
    if expected is None:
        assert decision.reasons[0].code == "main_red"
        return

    prior_projection = replace(labels, attributes={"labels": {FIX: login}})
    for stale in (
        replace(snapshot, labels=prior_projection),
        replace(snapshot, pull=replace(PULL, updated_at="2026-11-22T12:00:01Z")),
        replace(snapshot, labels=replace(labels, complete=False)),
    ):
        assert evaluate_gate(stale, POLICY, CHECKED_AT).reasons[0].code == "main_red"

    for blocked, code in (
        (replace(snapshot, checks=GitHubResource((), as_of=NOW)), "checks_below_minimum"),
        (
            replace(
                snapshot,
                threads=replace(
                    EMPTY_THREADS,
                    records=(
                        GitHubRecord(
                            "thread",
                            "review_thread",
                            {"id": "thread", "number": PULL.number, "resolved": False},
                        ),
                    ),
                ),
            ),
            "review_threads_unresolved",
        ),
        (replace(snapshot, main_ci=main()), "main_no_verdict"),
        (
            replace(snapshot, main_ci=main(record(3, "failure", jobs_complete=False))),
            "main_no_verdict",
        ),
    ):
        assert evaluate_gate(blocked, POLICY, CHECKED_AT).reasons[0].code == code


async def test_label_provenance_reads_past_a_full_page_without_link() -> None:
    pages: list[int] = []

    def label_event(identifier: int, action: str, login: str) -> dict[str, Any]:
        return {
            "id": identifier,
            "event": action,
            "actor": {"login": login, "type": "User"},
            "label": {"name": FIX},
        }

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.path.endswith("/pulls/4"):
            return httpx.Response(
                200, json={"head": {"sha": PULL.head_sha}, "updated_at": PULL.updated_at}
            )
        if request.url.path.endswith("/labels"):
            return httpx.Response(200, json=[{"name": FIX}])
        assert request.url.path.endswith("/events")
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 1:
            return httpx.Response(
                200,
                json=[
                    label_event(1, "labeled", "editor"),
                    *({"id": identifier, "event": "assigned"} for identifier in range(2, 101)),
                ],
            )
        assert page == 2
        return httpx.Response(
            200,
            json=[label_event(101, "unlabeled", "editor"), label_event(102, "labeled", "builder")],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        labels = await fetch_labels(GitHubReadClient(API, REPO), client, "fixture", PULL)
    assert pages == [1, 2]
    assert labels.attributes["labels"] == {FIX: "builder"}
    snapshot = GateSnapshot(PULL, None, labels=replace(labels, as_of=NOW))
    assert merge_gate.authorized_label(snapshot, POLICY, CHECKED_AT, FIX) is None


async def test_label_evidence_refuses_when_the_pr_changes_during_fetch() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/labels"):
            return httpx.Response(200, json=[{"name": FIX}])
        if request.url.path.endswith("/events"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "event": "labeled",
                        "actor": {"login": "editor", "type": "User"},
                        "label": {"name": FIX},
                    }
                ],
            )
        assert request.url.path.endswith("/pulls/4")
        return httpx.Response(
            200, json={"head": {"sha": PULL.head_sha}, "updated_at": "2026-11-24T00:00:00Z"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="PR changed during label poll"):
            await fetch_labels(GitHubReadClient(API, REPO), client, "fixture", PULL)


@pytest.mark.parametrize("incomplete", [False, True])
@pytest.mark.parametrize(
    ("conclusion", "verdict_kind"), [("success", "green"), ("startup_failure", "red")]
)
async def test_provider_workflow_filter_and_failed_jobs_count(
    incomplete: bool, conclusion: str, verdict_kind: str
) -> None:
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        calls.append(path)
        assert request.method == "GET"
        if path == "":
            return httpx.Response(200, json={"default_branch": BRANCH})
        if path == f"/branches/{BRANCH}":
            return httpx.Response(200, json={"commit": {"sha": MAIN_SHA}})
        if path == f"/actions/workflows/{WORKFLOW}/runs":
            assert dict(request.url.params) == {
                "branch": BRANCH,
                "page": "1",
                "per_page": "100",
            }
            return httpx.Response(
                200,
                json={
                    "total_count": 3,
                    "workflow_runs": [run(4, "failure"), run(3, conclusion), run(2, "failure")],
                },
            )
        if path == "/actions/runs/4/attempts/1/jobs":
            return httpx.Response(200, json={"total_count": int(incomplete), "jobs": []})
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        observed = await fetch_main_ci(api, client, "fixture", WORKFLOW, None, None)
    assert "/actions/runs" not in calls
    assert [entry.fields["id"] for entry in observed.records] == [4, 3]
    assert [path for path in calls if path.endswith("/jobs")] == ["/actions/runs/4/attempts/1/jobs"]
    assert observed.records[0].details["jobs_complete"] is not incomplete
    snapshot = GateSnapshot(None, None, main_ci=replace(observed, as_of=NOW))
    verdict = determine_main_verdict(snapshot, POLICY, CHECKED_AT)
    assert verdict.kind == ("unreadable" if incomplete else verdict_kind)


@pytest.mark.parametrize("ambiguous", [False, True])
async def test_configured_ci_requires_positive_default_branch_attribution(ambiguous: bool) -> None:
    fork = {**run(15, "success"), "head_repository": {"full_name": "fork/repo"}}
    same_repo_pr = {**run(14, "success"), "event": "pull_request_target"}
    candidate = run(13, "startup_failure")
    if ambiguous:
        del candidate["head_repository"]

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path.endswith(f"/actions/workflows/{WORKFLOW}/runs")
        runs = [fork, same_repo_pr, candidate, run(12, "success")]
        return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        if ambiguous:
            with pytest.raises(ValueError, match="establish the workflow run's repository"):
                await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
            return
        observed = await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
    assert [entry.fields["id"] for entry in observed.records] == [13]
    snapshot = GateSnapshot(None, None, main_ci=replace(observed, as_of=NOW))
    assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "red"


@pytest.mark.parametrize("prior_fault", [None, "missing", "different_sha", "different_attempt"])
async def test_pending_rerun_preserves_the_exact_previous_verdict(prior_fault: str | None) -> None:
    paths: list[str] = []
    earlier = run(4, "failure")
    if prior_fault == "different_sha":
        earlier["head_sha"] = OTHER_SHA
    if prior_fault == "different_attempt":
        earlier["run_attempt"] = 2

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        paths.append(path)
        assert request.method == "GET"
        if path == f"/actions/workflows/{WORKFLOW}/runs":
            runs = [run(5, None), {**run(4, None), "run_attempt": 2}, run(3, "success")]
            return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})
        if path == "/actions/runs/4/attempts/1":
            return (
                httpx.Response(404)
                if prior_fault == "missing"
                else httpx.Response(200, json=earlier)
            )
        assert path == "/actions/runs/4/attempts/1/jobs"
        return httpx.Response(200, json={"total_count": 1, "jobs": [status(41, "lint", "failure")]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        if prior_fault == "missing":
            with pytest.raises(GitHubUnavailable):
                await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
            return
        if prior_fault is not None:
            with pytest.raises(ValueError, match="establish the prior completed workflow attempt"):
                await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
            return
        observed = await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
        refreshed = await fetch_main_ci(api, client, "fixture", WORKFLOW, observed, main())
    assert observed == refreshed
    assert [entry.key for entry in observed.records] == ["4/1", "3/1"]
    assert paths.count("/actions/runs/4/attempts/1") == 1
    assert paths.count("/actions/runs/4/attempts/1/jobs") == 1
    snapshot = GateSnapshot(None, None, main_ci=replace(observed, as_of=NOW))
    assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "red"


async def test_poller_preserves_monitor_while_reading_configured_history(tmp_path: Path) -> None:
    fixture = Fixture()

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path != f"/actions/workflows/{WORKFLOW}/runs":
            return fixture.handle(request)
        assert request.method == "GET"
        return httpx.Response(200, json={"total_count": 1, "workflow_runs": [run(2, "success")]})

    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    clock = FixedClock(CHECKED_AT)
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    ledger.start()
    poller = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        ("image",),
        ci_workflow=WORKFLOW,
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await poller.poll(client)
            await poller.poll(client)
        recent = await ledger.github_resource(REPO, MAIN)
        assert recent is not None
        assert [entry.fields["id"] for entry in recent.records] == [50]
        assert recent.records[0].details["image_jobs"] == [status(70, "image", "success")]
        snapshot = await store.read_merge_gate(REPO, PULL.number)
        assert snapshot.main_ci is not None
        assert [entry.fields["id"] for entry in snapshot.main_ci.records] == [2]
        assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "green"
        assert f"/repos/{REPO}/actions/runs/2/attempts/1/jobs" not in fixture.requests
        workflow_events = [
            event for event in await store.events_after(0) if event.kind == "github.workflow_run"
        ]
        assert [event.fields["id"] for event in workflow_events] == [50]
    finally:
        await ledger.stop()
        await store.close()


async def test_store_reads_flake_proof_for_exact_repo_head_and_check_id(tmp_path: Path) -> None:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), FixedClock(CHECKED_AT))
    ledger.start()
    try:
        async with store.transaction() as transaction:
            await transaction.save_github_resource(
                REPO,
                MAIN_CI,
                "",
                main(record(4, "failure", job(31, "failure")), record(3, "success")),
            )
            await transaction.save_github_resource(REPO, LABELS, "4", GitHubResource(()))

        async def prove(repository: str, head: str, check: int) -> None:
            await ledger.run(
                "system",
                lambda unit: unit.append(
                    NewEvent(
                        "core",
                        MAIN_FLAKE_EVENT,
                        f"{repository}:{head}:{check}",
                        {"repository": repository, "head_sha": head, "check_id": check},
                    )
                ),
            )

        await prove("other/repo", MAIN_SHA, 31)
        await prove(REPO, OTHER_SHA, 31)
        await prove(REPO, MAIN_SHA, 32)
        snapshot = await store.read_merge_gate(REPO, 4)
        assert not snapshot.main_flakes
        assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "red"
        await prove(REPO, MAIN_SHA, 31)
        snapshot = await store.read_merge_gate(REPO, 4)
        assert snapshot.main_flakes == frozenset({(MAIN_SHA, 31)})
        assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "green"
    finally:
        await ledger.stop()
        await store.close()


def test_project_workflow_and_label_settings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    base = f'[projects.fixture.github]\nrepository = "{REPO}"\n'
    path.write_text(
        base
        + 'ci_workflow = "ci.yml"\nfix_label = "main-fix"\nauthorized_label_logins = ["Editor"]\n',
        encoding="utf-8",
    )
    policy = load_config(path, {}).github["fixture"].merge_gate_policy
    assert (policy.ci_workflow, policy.fix_label, policy.authorized_label_logins) == (
        WORKFLOW,
        FIX,
        ("editor",),
    )
    path.write_text(base + 'ci_workflow = "../ci.yml"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="ci_workflow must be a workflow filename or positive ID"):
        load_config(path, {})


def test_main_tip_grace_configuration(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    base = f'[projects.fixture.github]\nrepository = "{REPO}"\nwait_for_main_tip = true\n'
    path.write_text(base, encoding="utf-8")
    assert load_config(path, {}).github["fixture"].merge_gate_policy.main_tip_grace == timedelta(
        seconds=90
    )
    path.write_text(base + "main_tip_grace_seconds = 105\n", encoding="utf-8")
    assert load_config(path, {}).github["fixture"].merge_gate_policy.main_tip_grace == timedelta(
        seconds=105
    )
    for invalid in ("0", "true", "1.5"):
        path.write_text(base + f"main_tip_grace_seconds = {invalid}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="main_tip_grace_seconds must be an integer"):
            load_config(path, {})


@pytest.mark.parametrize("grace", [None, 600])
def test_main_tip_evidence_age_follows_the_poll_period(tmp_path: Path, grace: int | None) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        f'[projects.fixture.github]\nrepository = "{REPO}"\nci_workflow = "{WORKFLOW}"\n'
        "wait_for_main_tip = true\npoll_seconds = 300\n"
        + (f"main_tip_grace_seconds = {grace}\n" if grace is not None else ""),
        encoding="utf-8",
    )
    policy = load_config(path, {}).github["fixture"].merge_gate_policy
    assert policy.main_tip_grace == timedelta(seconds=90 if grace is None else grace)
    history = main(record(4, "success"))
    history = replace(
        history, attributes={**history.attributes, TIP_HAS_RUN: True, TIP_UNFINISHED: []}
    )
    snapshot = GateSnapshot(None, None, main_ci=history)
    expired = merge_gate._main_ci_read_expired  # pyright: ignore[reportPrivateUsage]
    tip_rule = merge_gate._rule_main_tip  # pyright: ignore[reportPrivateUsage]
    after_poll = CHECKED_AT + timedelta(seconds=300)
    assert not expired(snapshot, policy, after_poll)
    assert tip_rule(snapshot, policy, after_poll) is None
    assert expired(snapshot, policy, CHECKED_AT + timedelta(seconds=601))

    undispatched = replace(
        history,
        as_of=format_time(after_poll),
        attributes={**history.attributes, TIP_HAS_RUN: False, TIP_FIRST_SEEN: NOW},
    )
    reason = tip_rule(replace(snapshot, main_ci=undispatched), policy, after_poll)
    assert (reason is None) == (grace is None)


async def test_tip_observation_tracks_the_sha_and_finds_completed_runs_beyond_history() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        history = [run(7, "success", OTHER_SHA), run(6, "success")]
        head = request.url.params.get("head_sha")
        runs = [row for row in history if head is None or row["head_sha"] == head]
        return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})

    clock = FixedClock(CHECKED_AT)
    first_seen = format_time(clock.now())
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        initial = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, None, main(), tip_clock=clock
        )
        clock.advance(10)
        later = format_time(clock.now())
        same = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, initial, main(), tip_clock=clock
        )
        other = replace(main(), attributes={**main().attributes, "head_sha": OTHER_SHA})
        moved = await fetch_main_ci(api, client, "fixture", WORKFLOW, same, other, tip_clock=clock)
    assert [row.key for row in initial.records] == ["7/1"]
    assert initial.attributes[TIP_HAS_RUN] is True
    assert initial.attributes[TIP_UNFINISHED] == []
    assert same.as_of == later
    assert same.attributes[TIP_FIRST_SEEN] == first_seen
    assert moved.attributes[TIP_FIRST_SEEN] == later


async def test_slow_branch_read_and_poll_recovery_preserve_when_the_sha_became_known() -> None:
    clock = FixedClock(CHECKED_AT)
    read_at = format_time(clock.now())

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "":
            return httpx.Response(200, json={"default_branch": BRANCH})
        if path == f"/branches/{BRANCH}":
            clock.advance(30)
            return httpx.Response(200, json={"commit": {"sha": MAIN_SHA}})
        assert path in {"/actions/runs", f"/actions/workflows/{WORKFLOW}/runs"}
        return httpx.Response(200, json={"total_count": 0, "workflow_runs": []})

    old_branch = replace(
        main(),
        attributes={**main().attributes, "head_sha": OTHER_SHA, TIP_FIRST_SEEN: read_at},
        complete=False,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        fallback = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, None, old_branch, tip_clock=clock
        )
        first_seen = format_time(clock.now())
        recovered = await fetch_main(
            api, client, "fixture", (), old_branch, tip_clock=clock, previous_ci=fallback
        )
        refreshed = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, fallback, recovered, tip_clock=clock
        )
        branch_only = await fetch_main_ci(
            api,
            client,
            "fixture",
            WORKFLOW,
            None,
            replace(recovered, complete=False),
            tip_clock=clock,
        )
        newly_observed = await fetch_main(api, client, "fixture", (), None, tip_clock=clock)
    assert fallback.as_of == read_at
    assert first_seen != read_at
    assert fallback.attributes[TIP_FIRST_SEEN] == first_seen
    assert recovered.attributes[TIP_FIRST_SEEN] == first_seen
    assert refreshed.attributes[TIP_FIRST_SEEN] == first_seen
    assert branch_only.attributes[TIP_FIRST_SEEN] == first_seen
    assert newly_observed.attributes[TIP_FIRST_SEEN] == format_time(clock.now())


@pytest.mark.parametrize("attempt", [1, 2])
async def test_an_unfinished_tip_run_is_named_and_the_gate_can_wait_for_it(attempt: int) -> None:
    pending = {**run(7, None), "status": "queued", "run_attempt": attempt}
    older = {**run(6, None, OTHER_SHA), "run_attempt": 1}

    asked: list[str | None] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/actions/runs/7/attempts/1"):
            return httpx.Response(200, json=run(7, "success"))
        head = request.url.params.get("head_sha")
        asked.append(head)
        runs = [pending, older, run(4, "success", OTHER_SHA)]
        if head is not None:
            runs = [row for row in runs if row["head_sha"] == head]
        return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        unasked = await fetch_main_ci(api, client, "fixture", WORKFLOW, None, main())
        assert "tip_unfinished" not in unasked.attributes
        assert asked == [None]  # without the setting, no further request
        observed = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, None, main(), tip_clock=FixedClock(CHECKED_AT)
        )
    assert asked[-1] == MAIN_SHA
    # The older commit's unfinished run is not the tip's.
    assert observed.attributes["tip_unfinished"] == [7]
    snapshot = GateSnapshot(None, None, main_ci=replace(observed, as_of=NOW))
    assert determine_main_verdict(snapshot, POLICY, CHECKED_AT).kind == "green"
    rule = merge_gate._rule_main_tip  # pyright: ignore[reportPrivateUsage]
    assert rule(snapshot, POLICY, CHECKED_AT) is None  # the default is as before
    reason = rule(snapshot, replace(POLICY, wait_for_main_tip=True), CHECKED_AT)
    assert reason is not None
    assert (reason.code, reason.detail) == (
        "main_tip_unfinished",
        f"{BRANCH}'s tip {MAIN_SHA[:8]} has an unfinished CI run: 7",
    )
    # The verdict other readers use is the same with the setting on: only the gate waits.
    waiting = replace(POLICY, wait_for_main_tip=True)
    assert determine_main_verdict(snapshot, waiting, CHECKED_AT).kind == "green"


def test_a_red_main_stays_red_while_the_tip_runs() -> None:
    history = main(record(4, "failure", job(31, "failure"), sha=OTHER_SHA))
    history = replace(history, attributes={**history.attributes, "tip_unfinished": [7]})
    snapshot = GateSnapshot(None, None, main_ci=history)
    waiting = replace(POLICY, wait_for_main_tip=True)
    reason = merge_gate._rule_main(snapshot, waiting, CHECKED_AT)  # pyright: ignore[reportPrivateUsage]
    assert reason is not None
    assert reason.code == "main_red"
    # The tip rule never speaks for a main that is not green.
    assert merge_gate._rule_main_tip(snapshot, waiting, CHECKED_AT) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    "history",
    [
        # An older run of the tip under rerun, behind the tip's newer success.
        (run(7, "success"), {**run(6, None), "status": "queued", "run_attempt": 2}),
        # The branch went back to a built commit: another commit's success is listed first.
        (run(7, "success", OTHER_SHA), {**run(6, None), "status": "queued", "run_attempt": 2}),
    ],
)
async def test_an_unfinished_tip_run_is_found_behind_a_success(
    history: tuple[dict[str, Any], ...],
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/actions/runs/6/attempts/1"):
            return httpx.Response(200, json=run(6, "success"))
        head = request.url.params.get("head_sha")
        runs = [row for row in history if head is None or row["head_sha"] == head]
        return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        api = GitHubReadClient(API, REPO)
        observed = await fetch_main_ci(
            api, client, "fixture", WORKFLOW, None, main(), tip_clock=FixedClock(CHECKED_AT)
        )
    assert observed.attributes["tip_unfinished"] == [6]
    assert [row.key for row in observed.records] == ["7/1"]


def test_the_setting_refuses_evidence_that_never_asked_for_the_tips_runs() -> None:
    snapshot = GateSnapshot(None, None, main_ci=main(record(4, "success")))
    waiting = replace(POLICY, wait_for_main_tip=True)
    rule = merge_gate._rule_main_tip  # pyright: ignore[reportPrivateUsage]
    reason = rule(snapshot, waiting, CHECKED_AT)
    assert reason is not None
    assert reason.code == "main_tip_unfinished"
    assert rule(snapshot, POLICY, CHECKED_AT) is None


@pytest.mark.parametrize("waits", [False, True])
async def test_the_poller_asks_for_the_tips_runs_only_when_the_gate_waits(
    tmp_path: Path, waits: bool
) -> None:
    fixture = Fixture()
    asked: list[str | None] = []

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path != f"/actions/workflows/{WORKFLOW}/runs":
            return fixture.handle(request)
        head = request.url.params.get("head_sha")
        asked.append(head)
        return httpx.Response(200, json={"total_count": 1, "workflow_runs": [run(2, "success")]})

    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    clock = FixedClock(CHECKED_AT)
    policy = replace(POLICY, wait_for_main_tip=waits)
    ledger = Ledger(
        store,
        build_catalog(github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=policy,
    )
    ledger.start()
    poller = GitHubDetailPoller(
        ledger,
        clock,
        GitHubReadClient(API, REPO),
        LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
        ci_workflow=WORKFLOW,
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await poller.poll(client)
        held = await ledger.github_resource(REPO, MAIN_CI)
        assert held is not None
        assert held.attributes.get("tip_unfinished") == ([] if waits else None)
        assert (MAIN_SHA in asked) is waits
    finally:
        await ledger.stop()
        await store.close()
