"""Exercise flake evidence through the read poller and the durable project writer."""

from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import create_autospec

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, LocalGitHubCredential, PullRequestFetcher
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.item_sweep import sweep_settled_items
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import (
    FLAKE_CANDIDATE,
    FLAKE_EVENT,
    MAIN_FLAKE_EVENT,
    MainPair,
    _candidates,  # pyright: ignore[reportPrivateUsage]
    is_rollup_job,
    job_checks_dependencies,
    main_pairs,
    record_main_flakes,
    record_pull_flakes,
    record_same_head,
)
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.unit_of_work import UnitOfWork
from test_github_details import API, FIRST, LATER, MAIN_SHA, NOW, REPO, Fixture, status

FAILED_MAIN = "4" * 40
INTERMEDIATE = "5" * 40
COMPARE = f"/compare/{FAILED_MAIN}...{MAIN_SHA}"


def check(identifier: int, name: str, conclusion: str, sha: str, count: int) -> dict[str, Any]:
    return {
        **status(identifier, name, conclusion),
        "head_sha": sha,
        "check_suite": {"id": 7},
        "app": {"id": 8},
        "completed_at": LATER if conclusion == "success" else NOW,
        "output": {"annotations_count": count},
        "html_url": f"https://github.com/{REPO}/runs/{identifier}",
    }


def annotation(path: str, name: str) -> dict[str, Any]:
    return {"annotation_level": "failure", "path": path, "title": name, "message": "x" * 1000}


def passed_test(path: str, name: str) -> dict[str, Any]:
    return {
        "annotation_level": "notice",
        "path": path,
        "title": name,
        "message": "plotroom:test-outcome=passed",
    }


class FlakeFixture(Fixture):
    def __init__(self, fault: str = "") -> None:
        super().__init__()
        self.fault = fault
        self.late_annotation = False
        self.pr_reads = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/pulls/4" and self.fault in {"base_retargeted", "base_advanced"}:
            response = super().handle(request)
            current: dict[str, Any] = response.json()
            self.pr_reads += 1
            # The second read has an unchanged head, timestamp and file count.
            if self.pr_reads % 2 == 0:
                if self.fault == "base_retargeted":
                    current["base"]["ref"] = "release"
                else:
                    current["base"]["sha"] = INTERMEDIATE
            return httpx.Response(200, json=current)
        if self.fault == "omitted_intervening_files_link" and path.startswith("/commits/"):
            page = request.url.params.get("page")
            if path == f"/commits/{INTERMEDIATE}":
                self.requests.append(f"{path}?page={page}")
                assert request.method == "GET"
                files = (
                    [
                        {"filename": f"unrelated/{index}", "status": "modified"}
                        for index in range(100)
                    ]
                    if page == "1"
                    else [{"filename": "tests/test_main.py", "status": "modified"}]
                )
                return httpx.Response(200, json={"files": files})
            if path == f"/commits/{MAIN_SHA}":
                return httpx.Response(200, json={"files": []})
        main_annot = [annotation("tests/test_main.py", "test_main")]
        main_passed = [passed_test("tests/test_main.py", "test_main")]
        if self.fault == "mixed_main_failures":
            main_annot.append(annotation("changed.py", "test_changed"))
            main_passed.append(passed_test("changed.py", "test_changed"))
        if self.fault == "green_without_pass_evidence":
            main_passed[0]["message"] = "Tests passed"
        if self.fault == "green_with_different_test":
            main_passed[0]["title"] = "test_other"
        pr_count = int(self.fault == "annotations_unavailable")
        pr_checks = [
            check(101, "same-head", "failure", FIRST, pr_count),
            check(103, "outside-files", "failure", FIRST, 1),
        ]
        if self.step:
            pr_checks[0] = check(102, "same-head", "success", FIRST, 0)
        if self.late_annotation:
            pr_checks.append(check(101, "same-head", "failure", FIRST, 1))
        failed_main_check = check(104, "test", "failure", FAILED_MAIN, len(main_annot))
        if self.fault == "absent_run_url":
            del failed_main_check["html_url"]
            del pr_checks[1]["html_url"]
        main_changed = self.fault == "renamed_main_test"
        changed = (
            {
                "filename": "renamed.py",
                "status": "renamed",
                "previous_filename": "tests/test_main.py",
            }
            if main_changed
            else {"filename": "changed.py", "status": "modified"}
        )
        main_run = {
            **status(201, "ci", "success"),
            "workflow_id": 40,
            "head_sha": MAIN_SHA,
            "head_branch": "trunk",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "event": "push",
            "run_attempt": 1,
            "created_at": LATER,
        }
        older_run = {
            **main_run,
            **status(200, "ci", "failure"),
            "workflow_id": 41 if self.fault == "other_workflow" else 40,
            "head_sha": FAILED_MAIN,
            "created_at": NOW,
        }
        if self.fault == "foreign_main_success":
            main_run["head_repository"] = {"full_name": "contributor/fork"}
            main_run["event"] = "pull_request"
        responses = {
            f"/commits/{FIRST}/check-runs": {
                "check_runs": pr_checks,
                "total_count": len(pr_checks),
            },
            f"/commits/{FAILED_MAIN}/check-runs": {
                "check_runs": [failed_main_check],
                "total_count": 1,
            },
            f"/commits/{MAIN_SHA}/check-runs": {
                "check_runs": [check(105, "test", "success", MAIN_SHA, len(main_passed))],
                "total_count": 1,
            },
            "/actions/runs": {"workflow_runs": [main_run, older_run]},
            "/actions/runs/200/attempts/1/jobs": {"jobs": [self.job(2000, 104, "failure")]},
            "/actions/runs/201/attempts/1/jobs": {"jobs": [self.job(2001, 105, "success")]},
            "/check-runs/103/annotations": [annotation("tests/test_outside.py", "test_outside")],
            "/check-runs/104/annotations": main_annot,
            "/check-runs/105/annotations": main_passed,
            COMPARE: {
                "status": "ahead",
                "base_commit": {"sha": FAILED_MAIN},
                "merge_base_commit": {"sha": FAILED_MAIN},
                "total_commits": 2
                if self.fault
                in {
                    "incomplete_comparison",
                    "test_changed_and_reverted",
                    "omitted_intervening_files_link",
                }
                else 1,
                "commits": [
                    *(
                        [{"sha": INTERMEDIATE}]
                        if self.fault
                        in {"test_changed_and_reverted", "omitted_intervening_files_link"}
                        else []
                    ),
                    {"sha": MAIN_SHA},
                ],
                "files": [changed],
            },
            f"/commits/{INTERMEDIATE}": {
                "files": [{"filename": "tests/test_main.py", "status": "modified"}]
            },
            f"/commits/{MAIN_SHA}": {
                "files": [{"filename": "tests/test_main.py", "status": "modified"}]
            },
        }
        if path == "/check-runs/101/annotations":
            self.requests.append(path)
            assert request.method == "GET"
            if self.late_annotation:
                return httpx.Response(200, json=[annotation("late.py", "test_late")])
            return httpx.Response(503)
        if path in responses:
            self.requests.append(path)
            assert request.method == "GET"
            return httpx.Response(200, json=responses[path])
        return super().handle(request)

    @staticmethod
    def job(identifier: int, check_id: int, conclusion: str) -> dict[str, Any]:
        return {
            **status(identifier, "test", conclusion),
            "check_run_url": f"{API}/repos/{REPO}/check-runs/{check_id}",
        }


@pytest.mark.parametrize(
    ("fault", "expected", "main_proven"),
    [
        ("", {101, 103, 104}, True),
        ("absent_run_url", {101, 103, 104}, True),
        ("late_annotations", {101, 103, 104}, True),
        ("base_retargeted", {101, 104}, True),
        ("base_advanced", {101, 104}, True),
        ("green_without_pass_evidence", {101, 103}, False),
        ("green_with_different_test", {101, 103}, False),
        ("annotations_unavailable", {103, 104}, True),
        ("incomplete_comparison", {101, 103}, False),
        ("test_changed_and_reverted", {101, 103}, False),
        ("omitted_intervening_files_link", {101, 103}, False),
        ("renamed_main_test", {101, 103}, False),
        ("other_workflow", {101, 103}, False),
        ("foreign_main_success", {101, 103}, False),
        ("mixed_main_failures", {101, 103, 104}, False),
    ],
)
async def test_flake_patterns_are_durable_and_read_only(
    tmp_path: Path, fault: str, expected: set[int], main_proven: bool
) -> None:
    fixture = FlakeFixture(fault)
    clock = FixedClock()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    api = GitHubReadClient(API, REPO)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
            for restart in (False, True):
                if restart:
                    await store.close()
                    store = SqliteStore("demo", tmp_path)
                ledger = Ledger(
                    store, build_catalog(github_repository=REPO), clock, github_repository=REPO
                )
                ledger.start()
                puller = GitHubPoller(
                    ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1
                )
                details = GitHubDetailPoller(ledger, clock, api, credential)
                try:
                    if not restart:
                        await puller.poll(client)
                        await details.poll(client)
                        fixture.step = 1
                    await details.poll(client)
                    _, items = await ledger.read_next("clerk", 0, 100)
                    flakes = [item for item in items if item.kind == "flake_candidate"]
                    assert len(flakes) == (0 if restart else len(expected))
                    for item in flakes:
                        await ledger.execute("clerk", "ack", item.id, {"item": item.id})
                    if fault == "late_annotations" and not restart:
                        fixture.late_annotation = True
                        await details.poll(client)
                        _, items = await ledger.read_next("clerk", 0, 100)
                        assert all(item.kind != "flake_candidate" for item in items)
                finally:
                    await ledger.stop()
        events = await store.events_after(0)
        candidates = {
            event.fields["check_id"]: event for event in events if event.kind == FLAKE_EVENT
        }
        assert candidates.keys() == expected
        assert sum(event.kind == FLAKE_EVENT for event in events) == len(expected)
        if 101 in candidates:
            fallback = candidates[101]
            assert fallback.fields["pattern"] == "same_head_pass"
            assert fallback.fields["run_url"] == f"https://github.com/{REPO}/runs/101"
            assert fallback.fields["check_name"] == "same-head"
            assert "test_id" not in fallback.fields
        if 103 in candidates:
            assert candidates[103].fields["test_id"] == "test_outside"
            assert candidates[103].fields["pattern"] == "pr_unchanged_test"
            assert len(candidates[103].body) == 500
        if 104 in candidates:
            assert candidates[104].fields["test_id"] == "test_main"
            assert candidates[104].fields["pattern"] == "main_unchanged_test_pass"
            assert candidates[104].fields["success_head_sha"] == MAIN_SHA
        if fault == "absent_run_url":
            assert "run_url" not in candidates[103].fields
            assert "run_url" not in candidates[104].fields
        if fault == "late_annotations":
            assert "/check-runs/101/annotations" in fixture.requests
        if fault == "omitted_intervening_files_link":
            assert f"/commits/{INTERMEDIATE}?page=2" in fixture.requests
        assert sum(event.kind == MAIN_FLAKE_EVENT for event in events) == int(main_proven)
        if fault != "incomplete_comparison":
            assert fixture.requests.count(COMPARE) == int(
                fault not in {"other_workflow", "foreign_main_success"}
            )
    finally:
        await store.close()


async def test_pr_flake_writer_refuses_an_updated_pull_with_the_same_version() -> None:
    observed = PullRequest(REPO, 4, "worker", FIRST, REPO, "open", NOW, NOW, True, 1)
    uow = create_autospec(UnitOfWork, instance=True)
    uow.pull_request.return_value = replace(observed, updated_at=LATER)
    checks = GitHubResource(
        (
            GitHubRecord(
                "103",
                "check_run",
                {**status(103, "test", "failure"), "head_sha": FIRST},
                details={
                    "annotations": [{"path": "test.py", "test_id": "test", "excerpt": "failed"}],
                },
            ),
        )
    )
    files = GitHubResource(
        (),
        attributes={
            "head_sha": FIRST,
            "base_ref": "trunk",
            "base_sha": MAIN_SHA,
            "pull_version": observed.version,
            "pull_updated_at": observed.updated_at,
        },
    )
    await record_pull_flakes(uow, REPO, observed, checks, files)
    uow.append.assert_not_awaited()


def _annotation_row(path: str, test_id: str) -> dict[str, str]:
    return {"path": path, "test_id": test_id, "excerpt": "failed"}


async def _recorded_pull_candidates(
    *rows: tuple[str, tuple[dict[str, str], ...]],
    changed: tuple[str, ...] = ("src/app.py",),
    ignored: tuple[str, ...] = (),
) -> list[tuple[str, str, str]]:
    observed = PullRequest(REPO, 4, "worker", FIRST, REPO, "open", NOW, NOW, True, 1)
    uow = create_autospec(UnitOfWork, instance=True)
    uow.pull_request.return_value = observed
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=True)
    checks = GitHubResource(
        tuple(
            GitHubRecord(
                str(100 + index),
                "check_run",
                {**status(100 + index, name, "failure"), "head_sha": FIRST},
                details={"annotations": list(annotations)},
            )
            for index, (name, annotations) in enumerate(rows)
        )
    )
    files = GitHubResource(
        tuple(GitHubRecord(path, "file", {"path": path, "status": "modified"}) for path in changed),
        attributes={
            "head_sha": FIRST,
            "base_ref": "trunk",
            "base_sha": MAIN_SHA,
            "pull_version": observed.version,
            "pull_updated_at": observed.updated_at,
        },
    )
    await record_pull_flakes(uow, REPO, observed, checks, files, ignored_checks=ignored)
    return [
        (event.fields["check_name"], event.fields["path"], event.fields["pattern"])
        for (event,), _ in uow.append.await_args_list
    ]


GATE_POLICY = GatePolicy(ignore_checks=("Gate",))
POLICY = ("merge-policy", (_annotation_row(".github/workflows/ci.yml", "merge-policy"),))
REAL = ("tests", (_annotation_row("tests/test_x.py", "test_x"),))


@pytest.mark.parametrize("ignored", [(), ("merge-policy",)])
async def test_a_policy_job_refusing_on_a_workflow_path_is_not_a_flake_candidate(
    ignored: tuple[str, ...],
) -> None:
    assert await _recorded_pull_candidates(POLICY, ignored=ignored) == []


async def test_an_ignored_check_is_not_a_candidate_at_any_untouched_path() -> None:
    row = ("merge-policy", (_annotation_row("tests/test_x.py", "test_x"),))
    assert await _recorded_pull_candidates(row, ignored=("merge-policy",)) == []
    assert await _recorded_pull_candidates(row) == [
        ("merge-policy", "tests/test_x.py", "pr_unchanged_test")
    ]


async def test_a_real_test_failure_outside_the_pull_files_still_opens_a_candidate() -> None:
    assert await _recorded_pull_candidates(REAL, POLICY, ignored=("other",)) == [
        ("tests", "tests/test_x.py", "pr_unchanged_test")
    ]


async def test_only_the_test_annotation_of_a_mixed_check_is_a_candidate() -> None:
    mixed = (
        "tests",
        (_annotation_row(".github/workflows/ci.yml", "tests"), *REAL[1]),
    )
    assert await _recorded_pull_candidates(mixed) == [
        ("tests", "tests/test_x.py", "pr_unchanged_test")
    ]


async def test_an_annotation_on_a_changed_path_is_not_a_candidate() -> None:
    assert await _recorded_pull_candidates(REAL, changed=("tests/test_x.py",)) == []


def _failure_and_success(path: str, *, success_sha: str) -> tuple[GitHubRecord, GitHubRecord]:
    failure = GitHubRecord(
        "101",
        "check_run",
        {**status(101, "test", "failure"), "head_sha": FIRST},
        details={
            "app_id": 8,
            "suite_id": 7,
            "completed_at": 1,
            "annotations": [_annotation_row(path, "test_x")],
        },
    )
    success = GitHubRecord(
        "102",
        "check_run",
        {**status(102, "test", "success"), "head_sha": success_sha},
        details={
            "app_id": 8,
            "suite_id": 7,
            "completed_at": 2,
            "passed_tests": [{"path": path, "test_id": "test_x"}],
        },
    )
    return failure, success


@pytest.mark.parametrize("path", ["tests/test_x.py", ".github/workflows/ci.yml"])
async def test_same_head_pass_keeps_its_candidates_on_a_workflow_path(path: str) -> None:
    failure, success = _failure_and_success(path, success_sha=FIRST)
    checks = GitHubResource(
        (success,),
        attributes={
            "prior_failures": {failure.key: {"fields": failure.fields, "details": failure.details}}
        },
    )
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, checks)
    uow.append.assert_awaited_once()
    candidate = uow.append.await_args.args[0]
    assert (candidate.fields["pattern"], candidate.fields["path"]) == ("same_head_pass", path)


@pytest.mark.parametrize("annotated", [True, False])
@pytest.mark.parametrize(
    ("ignored", "opens"), [(("test",), False), (("other", "Test"), True), ((), True)]
)
async def test_same_head_pass_honors_ignore_checks(
    annotated: bool, ignored: tuple[str, ...], opens: bool
) -> None:
    failure, success = _failure_and_success("tests/test_x.py", success_sha=FIRST)
    if not annotated:
        # A check-level candidate: the failure carries no annotations, only a run link.
        failure = replace(failure, details={**failure.details, "annotations": [], "run_url": "u"})
        success = replace(success, details={**success.details, "junit_miss_remaining": 4})
    checks = GitHubResource(
        (success,),
        attributes={
            "prior_failures": {failure.key: {"fields": failure.fields, "details": failure.details}}
        },
    )
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, checks, ignored_checks=ignored)
    assert bool(uow.append.await_count) is opens


@pytest.mark.parametrize(
    ("ignored", "expected"),
    [
        (("same-head",), {103, 104}),  # a named job opens no candidate of either kind
        (("outside-files",), {101, 104}),  # an unnamed job that retried on its head still opens
        (("unrelated",), {101, 103, 104}),
        ((), {101, 103, 104}),
    ],
)
async def test_the_poller_applies_ignore_checks_to_same_head_candidates(
    tmp_path: Path, ignored: tuple[str, ...], expected: set[int]
) -> None:
    fixture = FlakeFixture()
    clock = FixedClock()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(github_repository=REPO),
        clock,
        github_repository=REPO,
        merge_gate_policy=GatePolicy(ignore_checks=ignored),
    )
    ledger.start()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
            await GitHubPoller(
                ledger, clock, REPO, credential, PullRequestFetcher(API, REPO), 1
            ).poll(client)
            details = GitHubDetailPoller(ledger, clock, GitHubReadClient(API, REPO), credential)
            await details.poll(client)
            fixture.step = 1  # the job named "same-head" fails, then passes on the same head
            await details.poll(client)
        events = await store.events_after(0)
        assert {
            event.fields["check_id"] for event in events if event.kind == FLAKE_EVENT
        } == expected
    finally:
        await ledger.stop()
        await store.close()


@pytest.mark.parametrize(
    ("path", "opens"), [("tests/test_x.py", True), (".github/workflows/ci.yml", False)]
)
async def test_main_unchanged_test_pass_ignores_only_workflow_paths(path: str, opens: bool) -> None:
    failure, success = _failure_and_success(path, success_sha=MAIN_SHA)
    comparison = GitHubResource((), attributes={"paths": ["src/app.py"]})
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_main_flakes(uow, REPO, MainPair(failure, success), comparison)
    if opens:
        candidate = uow.append.await_args_list[0].args[0]
        assert candidate.fields["pattern"] == "main_unchanged_test_pass"
        assert candidate.fields["path"] == path
    else:
        uow.append.assert_not_awaited()


@pytest.mark.parametrize(
    ("ignored", "kinds"),
    [
        (("test",), [MAIN_FLAKE_EVENT]),  # no candidate, but main's failure is still proven flaky
        (("other",), [FLAKE_EVENT, MAIN_FLAKE_EVENT]),
        ((), [FLAKE_EVENT, MAIN_FLAKE_EVENT]),
    ],
)
async def test_main_history_same_head_retry_honors_ignore_checks(
    ignored: tuple[str, ...], kinds: list[str]
) -> None:
    failure, success = _failure_and_success("tests/test_x.py", success_sha=FIRST)
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    pair = MainPair(failure, success, require_test_pass=True)
    await record_main_flakes(uow, REPO, pair, None, ignored_checks=ignored)
    assert [call.args[0].kind for call in uow.append.await_args_list] == kinds


async def test_a_named_job_still_opens_a_candidate_across_main_commits() -> None:
    failure, success = _failure_and_success("tests/test_x.py", success_sha=MAIN_SHA)
    comparison = GitHubResource((), attributes={"paths": ["src/app.py"]})
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_main_flakes(
        uow, REPO, MainPair(failure, success), comparison, ignored_checks=("test",)
    )
    candidate = uow.append.await_args_list[0].args[0]
    assert candidate.fields["pattern"] == "main_unchanged_test_pass"


SAME_HEAD_RECOVERIES: list[tuple[bool, tuple[dict[str, Any], ...], int | None]] = [
    (True, ({},), None),
    (True, ({"passed_tests": []},), None),
    (True, ({"passed_tests": [{"path": "test.py", "test_id": "different"}]},), None),
    (False, ({"junit_state": "deferred"}, {}), None),
    (False, ({"junit_state": "unreadable"}, {}), None),
    (False, ({"junit_miss_remaining": 2, "passed_tests": []},), 102),
    (
        False,
        (
            {"junit_evidence": True, "passed_tests": [{"path": "test.py", "test_id": "other"}]},
            {"passed_tests": [{"path": "test.py", "test_id": "unrelated"}]},
        ),
        None,
    ),
    (
        False,
        (
            {"junit_evidence": True, "passed_tests": [{"path": "test.py", "test_id": "other"}]},
            {"passed_tests": [{"path": "test.py", "test_id": "test"}]},
        ),
        103,
    ),
    (
        True,
        (
            {"junit_evidence": True, "passed_tests": []},
            {"passed_tests": [{"path": "test.py", "test_id": "test"}]},
        ),
        103,
    ),
    (False, ({},), 102),
]


@pytest.mark.parametrize(("junit_failure", "passes", "expected_id"), SAME_HEAD_RECOVERIES)
async def test_same_head_structured_recovery_evaluates_later_test_results(
    junit_failure: bool, passes: tuple[dict[str, Any], ...], expected_id: int | None
) -> None:
    failure = GitHubRecord(
        "101",
        "check_run",
        {**status(101, "test", "failure"), "head_sha": FIRST},
        details={
            "app_id": 8,
            "suite_id": 7,
            "completed_at": 1,
            "junit_evidence": junit_failure,
            "annotations": [{"path": "test.py", "test_id": "test", "excerpt": "failed"}],
        },
    )
    successes = tuple(
        GitHubRecord(
            str(identifier),
            "check_run",
            {**status(identifier, "test", "success"), "head_sha": FIRST},
            details={"app_id": 8, "suite_id": 7, "completed_at": 2, **details},
        )
        for identifier, details in enumerate(passes, 102)
    )
    checks = GitHubResource(
        successes,
        attributes={
            "prior_failures": {failure.key: {"fields": failure.fields, "details": failure.details}}
        },
    )
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, checks)
    if expected_id is None:
        uow.append.assert_not_awaited()
    else:
        uow.append.assert_awaited_once()
        assert uow.append.await_args.args[0].fields["success_check_id"] == expected_id

    runs = tuple(
        GitHubRecord(
            check.key,
            "workflow_run",
            {
                "head_sha": FIRST,
                "jobs": [{**check.fields, "check_run_id": check.fields["id"]}],
            },
            details={"workflow_id": 40},
        )
        for check in (*reversed(successes), failure)
    )
    uow.reset_mock()
    pairs = main_pairs(runs, {FIRST: checks})
    assert len(pairs) == len(successes)
    for pair in pairs:
        await record_main_flakes(uow, REPO, pair, None)
    if expected_id is None:
        uow.append.assert_not_awaited()
    else:
        candidate, proof = [call.args[0] for call in uow.append.await_args_list]
        assert candidate.kind == FLAKE_EVENT
        assert candidate.fields["success_check_id"] == expected_id
        assert proof.kind == MAIN_FLAKE_EVENT


@pytest.mark.parametrize("state", ["deferred", "unavailable", "unreadable"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_known_empty_failure_proves_nothing_until_the_pass_junit_resolves(
    legacy: bool, state: str
) -> None:
    failure = GitHubRecord(
        "101",
        "check_run",
        {**status(101, "test", "failure"), "head_sha": FIRST},
        details={"run_url": "https://example.test/run/101", "annotations": []},
    )
    # An observed transition on the same check ID is enough for check-only fallback.
    success = GitHubRecord(
        failure.key,
        "check_run",
        {**status(101, "test", "success"), "head_sha": FIRST},
        details={"junit_state": state},
    )
    checks = GitHubResource(
        (success,),
        attributes={
            "prior_failures": {failure.key: {"fields": failure.fields, "details": failure.details}}
        },
    )
    uow = create_autospec(UnitOfWork, instance=True)
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, checks)
    await record_main_flakes(uow, REPO, MainPair(failure, success), None)
    # The check's own failure and pass on one head is a candidate at once, but no main proof.
    assert [call.args[0].kind for call in uow.append.await_args_list] == [FLAKE_EVENT] * 2
    uow.reset_mock()

    resolved = replace(success, details={} if legacy else {"junit_miss_remaining": 4})
    await record_same_head(uow, REPO, replace(checks, records=(resolved,)))
    uow.append.assert_awaited_once()
    candidate = uow.append.await_args.args[0]
    assert candidate.kind == FLAKE_EVENT
    assert "test_id" not in candidate.fields

    uow.reset_mock()
    await record_main_flakes(uow, REPO, MainPair(failure, resolved), None)
    candidate, proof = [call.args[0] for call in uow.append.await_args_list]
    assert candidate.kind == FLAKE_EVENT
    assert "test_id" not in candidate.fields
    assert proof.kind == MAIN_FLAKE_EVENT


RUNNER_EXIT = {"path": ".github", "test_id": "", "excerpt": "Process completed with exit code 1."}
RUNNER_LOST = {"path": ".github", "test_id": "", "excerpt": "The runner lost communication."}
TITLED_REFUSAL = {"path": ".github", "test_id": "Gate", "excerpt": "main's latest CI run is red"}


def _same_head_pair(
    failure_details: dict[str, Any], success_details: dict[str, Any] | None = None
) -> tuple[GitHubRecord, GitHubRecord]:
    shared = {"app_id": 8, "suite_id": 7, "run_url": "https://example.test/run/101"}
    failure = GitHubRecord(
        "101",
        "check_run",
        {**status(101, "test", "failure"), "head_sha": FIRST},
        details={**shared, "completed_at": 1, **failure_details},
    )
    success = GitHubRecord(
        "102",
        "check_run",
        {**status(102, "test", "success"), "head_sha": FIRST},
        details={**shared, "completed_at": 2, **(success_details or {})},
    )
    return failure, success


def _attempt_check(
    identifier: int,
    name: str,
    attempt: int,
    *,
    start: int = 10,
    end: int = 20,
    runner: int = 40,
    conclusion: str = "failure",
) -> GitHubRecord:
    return GitHubRecord(
        str(identifier),
        "check_run",
        {**status(identifier, name, conclusion), "head_sha": FIRST},
        details={
            "app_id": 8,
            "suite_id": 7,
            "run_url": "https://example.test/run/500",
            "completed_at": end,
            "annotations": [RUNNER_EXIT] if conclusion == "failure" else [],
            "actions_job": {
                "run_id": 500,
                "attempt": attempt,
                "started_at": start,
                "completed_at": end,
                "runner_id": runner,
            },
        },
    )


async def _same_head_candidate_ids(
    failures: tuple[GitHubRecord, ...],
    *successes: GitHubRecord,
    ignored: tuple[str, ...] = (),
    recorded: tuple[int, ...] = (),
) -> list[int]:
    checks = GitHubResource(
        successes,
        attributes={
            "prior_failures": {
                failure.key: {"fields": failure.fields, "details": failure.details}
                for failure in failures
            }
        },
    )
    events = {f"{REPO}:{FIRST}:{identifier}": SimpleNamespace() for identifier in recorded}

    def find_event(_source: str, _kind: str, key: str) -> SimpleNamespace | None:
        return events.get(key)

    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.side_effect = find_event
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, checks, ignored_checks=ignored)
    return [call.args[0].fields["check_id"] for call in uow.append.await_args_list]


async def test_a_carried_job_opens_one_same_head_candidate() -> None:
    original = _attempt_check(101, "test shard", 1)
    copy = _attempt_check(102, "test shard", 2)
    success = _attempt_check(103, "test shard", 3, start=50, end=60, conclusion="success")
    another_pass = _attempt_check(104, "test shard", 4, start=70, end=80, conclusion="success")
    assert await _same_head_candidate_ids((copy, original), success, another_pass) == [101]


async def test_late_job_attribution_keeps_an_already_recorded_candidate() -> None:
    original = _attempt_check(101, "test shard", 1)
    copy = _attempt_check(102, "test shard", 2)
    success = _attempt_check(103, "test shard", 3, start=50, end=60, conclusion="success")
    assert await _same_head_candidate_ids((original, copy), success, recorded=(102,)) == [102]


async def test_carried_test_evidence_takes_precedence_over_a_new_check_only_candidate() -> None:
    original = _attempt_check(101, "test shard", 1)
    copy = _attempt_check(102, "test shard", 2)
    named = {"path": "tests/suite.py", "test_id": "tests/suite.py::test_shard"}
    copy.details["annotations"] = [{**named, "excerpt": "assertion failed"}]
    success = _attempt_check(103, "test shard", 3, start=50, end=60, conclusion="success")
    success.details["passed_tests"] = [named]
    assert await _same_head_candidate_ids((original, copy), success) == [102]


@pytest.mark.parametrize(("start", "end", "runner"), [(11, 20, 40), (10, 21, 40), (10, 20, 41)])
async def test_distinct_same_head_failures_each_open_a_candidate(
    start: int, end: int, runner: int
) -> None:
    original = _attempt_check(101, "test shard", 1)
    copy = _attempt_check(102, "test shard", 2)
    distinct = _attempt_check(103, "test shard", 3, start=start, end=end, runner=runner)
    success = _attempt_check(104, "test shard", 4, start=50, end=60, conclusion="success")
    assert await _same_head_candidate_ids((original, copy, distinct), success) == [101, 103]


async def test_a_rollup_of_a_candidate_in_its_attempt_opens_nothing() -> None:
    shard = _attempt_check(101, "test shard", 1)
    rollup = _attempt_check(102, "CI checks", 1, start=20, end=25)
    other = _attempt_check(103, "integration tests", 1, start=21, end=35)
    rollup.details["actions_job"]["preceding_failures"] = [shard.key]
    successes = tuple(
        _attempt_check(index, failure.fields["name"], 2, start=50, end=60, conclusion="success")
        for index, failure in enumerate((shard, rollup, other), 104)
    )
    assert await _same_head_candidate_ids((rollup, shard, other), *successes) == [101, 103]
    assert await _same_head_candidate_ids((rollup, shard), *successes, ignored=("test shard",)) == [
        102
    ]
    # An unrelated candidate does not cover a second possible dependency.
    dependency = _attempt_check(107, "another shard", 1, start=10, end=19)
    rollup.details["actions_job"]["preceding_failures"] = [shard.key, dependency.key]
    assert await _same_head_candidate_ids((rollup, shard, dependency), *successes) == [102, 101]
    # An aggregate name cannot hide a failure in a separate step such as job setup.
    rollup.details["actions_job"]["preceding_failures"] = [shard.key]
    rollup.details["actions_job"]["checks_dependencies"] = False
    assert await _same_head_candidate_ids((rollup, shard), *successes) == [102, 101]


def _ran(*named: tuple[str, str | None]) -> list[dict[str, Any]]:
    return [{"name": name, "conclusion": conclusion} for name, conclusion in named]


SETUP, DONE = ("Set up job", "success"), ("Complete job", "success")


@pytest.mark.parametrize(
    ("steps", "checks"),
    [
        ([], None),
        (_ran(SETUP, ("Every check passed", None), DONE), None),  # no failed step known
        (_ran(SETUP, ("Check job results", "failure"), DONE), True),
        (_ran(SETUP, ("Every check passed", "failure"), DONE), True),  # #407
        (_ran(SETUP, ("Every check passed", "failure"), ("Notify", "skipped"), DONE), True),
        (_ran(("Initialize containers", "success"), ("Gate", "failure"), DONE), True),
        (_ran(SETUP, ("Checkout", "success"), ("Run tests", "failure"), DONE), None),
        (_ran(SETUP, ("Build", "failure"), ("Test", "failure"), DONE), None),
        (_ran(("Set up job", "failure")), False),
        (_ran(SETUP, ("Every check passed", "failure"), ("Complete job", "failure")), False),
        (_ran(SETUP, ("Checkout", "success"), ("Post Checkout", "failure"), DONE), False),
        (_ran(SETUP, ("Pre Run x", "failure"), ("Run x", "success"), DONE), False),
        (_ran(SETUP, ("Pre Run x", "success"), ("Run x", "failure"), ("Post Run x", None)), True),
        # A step the workflow names "Post ..." is its own.
        (_ran(SETUP, ("Post status", "failure"), DONE), True),
        (_ran(SETUP, ("Run tests", "failure"), ("Post results", "success"), DONE), None),
    ],
)
def test_a_roll_up_is_told_by_its_steps(steps: list[dict[str, Any]], checks: bool | None) -> None:
    assert job_checks_dependencies(steps) is checks


@pytest.mark.parametrize(
    ("name", "checks", "rollup"),
    [
        ("CI checks", None, True),  # the name decides when the steps do not
        ("CI / roll-up", None, True),
        ("integration", None, False),
        ("integration", True, True),  # one step of its own, any name
        ("CI checks", False, False),  # a failed setup step is not hidden by the name
    ],
)
def test_a_roll_up_name_counts_unless_a_github_step_failed(
    name: str, checks: bool | None, rollup: bool
) -> None:
    assert is_rollup_job(name, checks) is rollup


async def test_a_one_step_job_that_fails_on_its_own_accounts_for_its_roll_up() -> None:
    smoke = _attempt_check(101, "smoke", 1)
    smoke.details["actions_job"]["checks_dependencies"] = True  # one step of its own
    rollup = _attempt_check(102, "CI checks", 1, start=21, end=25)
    rollup.details["actions_job"]["preceding_failures"] = [smoke.key]
    successes = tuple(
        _attempt_check(index, failure.fields["name"], 2, start=50, end=60, conclusion="success")
        for index, failure in enumerate((smoke, rollup), 103)
    )
    assert await _same_head_candidate_ids((smoke, rollup), *successes) == [101]


@pytest.mark.parametrize(
    ("failure_details", "success_details", "proven"),
    [
        ({"annotations": []}, {}, True),
        ({"annotations": [RUNNER_EXIT]}, {}, False),
        ({"annotations": [{"path": ".github", "test_id": "", "excerpt": "..."}]}, {}, False),
        ({"annotations": [RUNNER_LOST, RUNNER_EXIT]}, {}, False),
        ({"annotations": [{"path": "tests/test_x.py", "test_id": "", "excerpt": "e"}]}, {}, False),
        ({"junit_state": "unavailable"}, {}, False),
        ({"junit_state": "deferred"}, {}, False),
        ({"junit_state": "retry_deferred"}, {}, False),
        ({"junit_state": "pending", "annotations": []}, {}, False),
        ({"junit_state": "no_report", "annotations": []}, {}, True),
        ({"junit_state": "unreadable"}, {}, False),
        ({"junit_state": "unreadable", "annotations": [RUNNER_EXIT]}, {}, False),
        ({"junit_state": "unavailable", "annotations": [RUNNER_EXIT]}, {}, False),
        ({"annotations": []}, {"junit_state": "deferred"}, False),
        ({"annotations": [RUNNER_EXIT]}, {"junit_state": "unavailable"}, False),
        ({"annotations": []}, {"junit_state": "unreadable"}, False),
    ],
)
def test_a_same_head_pass_with_no_named_test_is_a_check_candidate(
    failure_details: dict[str, Any], success_details: dict[str, Any], proven: bool
) -> None:
    failure, success = _same_head_pair(failure_details, success_details)
    candidates, fully_proven = _candidates(failure, success)
    assert [(found.pattern, found.evidence) for found in candidates] == [("same_head_pass", None)]
    # Opening a candidate is advice. Only what proved a main flake before still does.
    assert fully_proven is proven


@pytest.mark.parametrize("annotations", [[TITLED_REFUSAL], [RUNNER_EXIT, TITLED_REFUSAL]])
def test_a_stated_refusal_reason_is_never_a_candidate(annotations: list[dict[str, str]]) -> None:
    failure, success = _same_head_pair({"annotations": annotations})
    assert _candidates(failure, success) == ((), False)
    assert _candidates(failure, None, number=1, changed_paths={"src/x.py"}) == ((), False)


def test_a_gate_annotation_across_heads_is_not_a_candidate() -> None:
    failure, _ = _same_head_pair({"annotations": [TITLED_REFUSAL]})
    assert _candidates(failure, None, number=1, changed_paths={"src/x.py"}) == ((), False)


def test_a_failure_whose_annotations_could_not_be_read_stays_unknown() -> None:
    failure, success = _same_head_pair({})
    assert _candidates(failure, success) == ((), False)


@pytest.mark.parametrize(
    ("context", "kept"),
    [
        ({"pattern": "pr_unchanged_test", "path": ".github"}, False),
        ({"pattern": "same_head_pass", "path": ".github"}, False),
        ({"pattern": "pr_unchanged_test", "path": ".github/workflows/ci.yml"}, False),
        ({"pattern": "same_head_pass", "path": ".github/workflows/ci.yml"}, True),
        ({"pattern": "pr_unchanged_test", "path": "tests/test_x.py"}, True),
        ({"pattern": "same_head_pass"}, True),
        ({"pattern": "same_head_pass", "check_name": "Gate"}, False),
        ({"pattern": "pr_unchanged_test", "path": "tests/x.py", "check_name": "Gate"}, False),
        ({"pattern": "main_unchanged_test_pass", "path": "tests/x.py", "check_name": "Gate"}, True),
    ],
)
async def test_the_tick_closes_candidates_the_current_rules_would_not_open(
    tmp_path: Path, context: dict[str, str], kept: bool
) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    ledger = Ledger(store, build_catalog(github_repository=REPO), FixedClock())
    ledger.start()
    try:
        row = {"check_name": "test", **context}
        await ledger.run("system", lambda uow: uow.raise_item(FLAKE_CANDIDATE, "old", "clerk", row))
        await ledger.run(
            "system", partial(sweep_settled_items, repository=REPO, policy=GATE_POLICY)
        )
        _, items = await ledger.read_next("orchestrator", 0, 50)
        assert [item.kind for item in items] == ([FLAKE_CANDIDATE] if kept else [])
    finally:
        await ledger.stop()
        await store.close()
