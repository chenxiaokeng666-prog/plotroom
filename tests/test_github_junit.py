"""Exercise JUnit reads with synthetic API metadata and a loopback archive endpoint."""

import asyncio
import hashlib
import io
import logging
import re
import zipfile
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock, create_autospec

import httpx
import pytest

from fakes import START, FixedClock
from plotroom.adapters.github import (
    GitHubPoller,
    GitHubRateLimited,
    GitHubUnavailable,
    LocalGitHubCredential,
    PullRequestFetcher,
)
from plotroom.adapters.github import ci as ci_adapter
from plotroom.adapters.github import (
    details as details_adapter,
)
from plotroom.adapters.github import junit as junit_adapter
from plotroom.adapters.github.ci import (
    JUNIT_MISS_REFRESHES,
    JUNIT_UNAVAILABLE_REFRESHES,
    JUnitBudget,
    fetch_checks,
)
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.junit import (
    MAX_ARCHIVE,
    STALLED_RUN_HOURS,
    JUnitCache,
    JUnitFinal,
    JUnitReader,
    _download_url,  # pyright: ignore[reportPrivateUsage]
)
from plotroom.adapters.github.junit_xml import MAX_XML, junit_evidence
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.github import JUNIT_WAIT, ObservedPull, apply_pull_poll
from plotroom.core.github_projection import CHECKS, GitHubRecord, GitHubResource, apply_resource
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import (
    FLAKE_EVENT,
    MAIN_FLAKE_EVENT,
    main_pairs,
    prior_check_failures,
    record_main_flakes,
    record_same_head,
)
from plotroom.core.unit_of_work import UnitOfWork
from test_github_details import NOW
from test_merge_flakes import (
    API,
    FAILED_MAIN,
    FIRST,
    MAIN_SHA,
    REPO,
    FlakeFixture,
    annotation,
    check,
    passed_test,
    status,
)

RESULTS = {
    101: (FIRST, "same-head", "failure", "test_same"),
    102: (FIRST, "same-head", "success", "test_same"),
    103: (FIRST, "outside-files", "failure", "test_outside"),
    104: (FAILED_MAIN, "test", "failure", "test_main"),
    105: (MAIN_SHA, "test", "success", "test_main"),
    106: (MAIN_SHA, "unrelated", "success", "test_quiet"),
}
RUNS = {FIRST: 300, FAILED_MAIN: 200, MAIN_SHA: 201}
PRIVATE_MARKER = "synthetic-raw-report-only"


def _steps(*named: tuple[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "conclusion": conclusion} for name, conclusion in named]


ROLLUP_STEP = _steps(("Check matrix results", "failure"))
# A roll-up whose one step has any name: only GitHub's own steps around it.
ONE_STEP = _steps(
    ("Set up job", "success"), ("Every check passed", "failure"), ("Complete job", "success")
)
# A job that checks out code and runs something has a failed step of its own.
OWN_WORK = _steps(
    ("Set up job", "success"),
    ("Run actions/checkout@v5", "success"),
    ("Verify", "failure"),
    ("Post Run actions/checkout@v5", "success"),
    ("Complete job", "success"),
)


@pytest.mark.parametrize(
    ("rollup", "rollup_steps", "candidates"),
    [
        ("Results", ROLLUP_STEP, [101]),
        ("Results", ONE_STEP, [101]),  # any step name (#407)
        ("CI checks", OWN_WORK, [101]),  # a roll-up name counts with known steps (#407)
        ("integration", OWN_WORK, [101, 108]),  # a real failure keeps its candidate
        ("CI checks", _steps(("Set up job", "failure")), [101, 108]),  # setup is not hidden
    ],
)
async def test_existing_junit_job_lists_supply_same_head_deduplication(
    rollup: str, rollup_steps: list[dict[str, str]], candidates: list[int]
) -> None:
    attempts = (
        ((101, "test shard", "failure", 0, 10),),
        ((109, "test shard", "failure", 0, 10), (108, rollup, "failure", 11, 12)),
        ((102, "test shard", "success", 20, 30), (110, rollup, "success", 31, 32)),
    )
    _phase = 0
    requests: list[str] = []

    def stamp(seconds: int) -> str:
        return f"2026-11-22T12:00:{seconds:02}Z"

    jobs = {
        identifier: {
            **status(identifier, name, conclusion),
            "run_id": 300,
            "run_attempt": attempt,
            "head_sha": FIRST,
            "check_run_url": f"{API}/repos/{REPO.upper()}/check-runs/{identifier}",
            "started_at": stamp(start),
            "completed_at": stamp(end),
            "runner_id": 41,
            "steps": (rollup_steps if identifier == 108 else [{"started_at": stamp(start + 1)}]),
        }
        for attempt, entries in enumerate(attempts, 1)
        for identifier, name, conclusion, start, end in entries
    }

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        requests.append(path)
        assert request.method == "GET"
        if path == f"/commits/{FIRST}/check-runs":
            current = [
                {
                    **check(identifier, name, conclusion, FIRST, int(conclusion == "failure")),
                    "app": {"id": 8, "slug": "github-actions"},
                    "completed_at": stamp(end),
                }
                for identifier, name, conclusion, _, end in attempts[_phase]
            ]
            return httpx.Response(200, json={"check_runs": current, "total_count": len(current)})
        if path == "/actions/runs":
            identity = {"id": 70, "full_name": REPO}
            run = {
                "id": 300,
                "check_suite_id": 7,
                "head_sha": FIRST,
                "repository": identity,
                "head_repository": identity,
                "run_attempt": 3,
                "status": "completed",
            }
            return httpx.Response(200, json={"workflow_runs": [run], "total_count": 1})
        if path.startswith("/actions/jobs/"):
            return httpx.Response(200, json=jobs[int(path.rsplit("/", 1)[-1])])
        if path == f"/actions/runs/300/attempts/{_phase + 1}/jobs":
            listed = [jobs[entry[0]] for entry in attempts[_phase]]
            return httpx.Response(200, json={"jobs": listed, "total_count": len(listed)})
        if path == "/actions/runs/300/artifacts":
            # A report of another job: the run holds reports, so each failed job is listed.
            other = {"name": "plotroom-junit-300-9-" + "0" * 64}
            return httpx.Response(200, json={"artifacts": [other], "total_count": 1})
        if path.endswith("/annotations"):
            return httpx.Response(
                200,
                json=[
                    {**annotation(".github", ""), "message": "Process completed with exit code 1."}
                ],
            )
        raise AssertionError(path)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        api = GitHubReadClient(API, REPO)
        previous = None
        for _phase in range(len(attempts)):
            previous = await fetch_checks(api, client, "fixture", FIRST, previous)
            if _phase == 1:
                # A failed check-list refresh keeps known failures but invalidates
                # the current list cache. The next poll can still defer JUnit.
                previous = await fetch_checks(
                    api,
                    client,
                    "fixture",
                    FIRST,
                    replace(previous, complete=False),
                    allow_junit_lookup=False,
                )
    assert previous is not None
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, REPO, previous)
    assert [call.args[0].fields["check_id"] for call in uow.append.await_args_list] == candidates
    assert requests.count("/actions/runs") == 3
    # A failed job is listed in its attempt; a passed one with no report needs only its own
    # job read, so the last attempt's two passes cost two job reads and no list.
    assert sum(path.startswith("/actions/jobs/") for path in requests) == 4
    assert sum(path.endswith("/jobs") for path in requests) == 2


def zipped(document: str | bytes, *, members: tuple[str, ...] = ("junit.xml",)) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member in members:
            archive.writestr(member, document)
    return target.getvalue()


def report(identifier: int, *, skipped: bool = False) -> bytes:
    _, _, conclusion, test = RESULTS[identifier]
    result = '<failure message="' + "x" * 750 + '"/>' if conclusion == "failure" else ""
    if skipped:
        result = "<skipped/>"
    return zipped(
        f'<testsuites><testsuite tests="1" failures="{int(conclusion == "failure")}" '
        f'skipped="{int(skipped)}"><testcase classname="module" name="{test}" '
        f'file="tests/{test}.py">{result}<system-out>{PRIVATE_MARKER}</system-out>'
        "</testcase></testsuite></testsuites>"
    )


class ArchiveServer:
    def __init__(self) -> None:
        self.origin = ""
        self.downloads: list[str] = []
        self.bodies: dict[int, bytes] = {}
        self.fault = ""

    async def respond(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            start, *headers = request.strip().split("\r\n")
            request_headers = httpx.Headers(
                {name: value for name, value in (line.split(": ", 1) for line in headers)}
            )
            assert request_headers.get("Accept-Encoding") == "identity"
            assert "Authorization" not in request_headers
            assert "Cookie" not in request_headers
            assert "X-Provider-Credential" not in request_headers
            method, target, _ = start.split(" ")
            assert method == "GET"
            self.downloads.append(target)
            path = httpx.URL(target).path
            identifier = int(path.removeprefix("/blob/"))
            body = self.bodies[identifier]
            if self.fault == "redirect":
                writer.write(b"HTTP/1.1 302 Found\r\nLocation: /should-not-follow\r\n\r\n")
            else:
                if self.fault == "oversized_body":
                    body += b"x"
                elif self.fault == "truncated_body":
                    body = body[:-1]
                extra = "Content-Encoding: gzip\r\n" if self.fault == "encoded" else ""
                writer.write(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n"
                    f"{extra}Set-Cookie: blob=discard\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


@pytest.fixture
async def blob() -> AsyncIterator[ArchiveServer]:
    fixture = ArchiveServer()
    async with await asyncio.start_server(fixture.respond, "127.0.0.1", 0) as server:
        fixture.origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        yield fixture


class JUnitFixture(FlakeFixture):
    def __init__(self, blob: ArchiveServer, fault: str = "", *, single_check: bool = False) -> None:
        super().__init__()
        self.blob = blob
        self.junit_fault = fault
        self.single_check = single_check
        self.lookups: list[str] = []
        # A live run's artifacts are asked by name, so a misnamed answer is seen as such.
        self.run_status = "in_progress" if fault == "wrong_name" else "completed"
        self.run_attempt: int | None = None  # the check head's run attempt, when not the default
        self.run_started_at: str | None = None  # when the check head's latest attempt began
        # A one-poll gap in the check list: "suite" leaves out the check suite, and
        # "annotations" makes check 101's annotations unreadable.
        self.check_gap = ""
        self.missing_completion = False
        # The attempt each check's job ran in. An Actions job's id is its check run's id.
        self.attempts = {identifier: 2 if identifier == 102 else 1 for identifier in RESULTS}
        self.blob.bodies.update(
            {
                identifier: report(
                    identifier,
                    skipped=(fault, identifier)
                    in {("skipped_success", 105), ("skipped_same_head", 102)},
                )
                for identifier in RESULTS
            }
        )
        if fault == "invalid_report":
            self.blob.bodies[101] = zipped("<testsuite>")
        elif fault == "undecodable_report":
            self.blob.bodies[101] = zipped("<testsuite/>".encode("utf-16"))

    def run(self, sha: str) -> dict[str, Any]:
        run = RUNS[sha]
        identity = {"id": 70, "full_name": REPO}
        return {
            **status(run, "ci", "success" if sha == MAIN_SHA else "failure"),
            "check_suite_id": run if self.junit_fault != "wrong_suite" else 400,
            "workflow_id": 40,
            "head_sha": (
                "0" * 40
                if self.junit_fault == "wrong_head"
                else None
                if self.junit_fault == "null_run_head"
                else sha
            ),
            "head_branch": "worker" if sha == FIRST else "trunk",
            "repository": identity,
            "head_repository": (
                {"id": 71, "full_name": "contributor/fork"}
                if self.junit_fault == "fork" and sha == FIRST
                else identity
            ),
            "event": "push",
            "status": self.run_status,
            "run_attempt": (
                self.run_attempt
                if sha == FIRST and self.run_attempt is not None
                else 2
                if sha == FIRST and (self.step or self.junit_fault == "carried_over")
                else 1
            ),
            "created_at": "2026-11-22T12:00:02Z" if sha == MAIN_SHA else "2026-11-22T12:00:00Z",
            **(
                {"run_started_at": self.run_started_at}
                if sha == FIRST and self.run_started_at is not None
                else {}
            ),
        }

    def job_row(self, identifier: int) -> dict[str, Any]:
        sha, name, conclusion, _ = RESULTS[identifier]
        return {
            **status(
                identifier,
                name if self.junit_fault != "empty_name" else "",
                conclusion if self.junit_fault != "wrong_outcome" else "success",
            ),
            "check_run_url": f"{self.blob.origin}/repos/{REPO}/check-runs/{identifier}",
            "run_id": RUNS[sha],
            "run_attempt": self.attempts[identifier],
            "head_sha": sha,
        }

    def own_job(self, identifier: int) -> httpx.Response:
        """The check's own job, read directly by its id."""
        if self.junit_fault == "not_a_job":
            return httpx.Response(404, json={"message": "Not Found"})
        if self.junit_fault == "job_unavailable":
            return httpx.Response(502)
        job = self.job_row(identifier)
        if self.junit_fault in {"carried_over", "future_attempt"}:
            # Carried over: an attempt whose list does not have it. Future: above the run's.
            job["run_attempt"] += 1
        elif self.junit_fault == "wrong_job_link":
            job["check_run_url"] = f"{self.blob.origin}/repos/{REPO}/check-runs/{identifier + 1}"
        elif self.junit_fault == "wrong_job_id":
            job["id"] += 1
        elif self.junit_fault == "wrong_job_run":
            job["run_id"] = 999
        elif self.junit_fault == "wrong_job_head":
            job["head_sha"] = "0" * 40
        return httpx.Response(200, json=job)

    def artifact(self, identifier: int, name: str) -> dict[str, Any]:
        sha, _, _, _ = RESULTS[identifier]
        body = self.blob.bodies[identifier]
        return {
            "id": identifier,
            "name": name if self.junit_fault != "wrong_name" else f"{name}-other",
            "size_in_bytes": len(body) if self.junit_fault != "size_limit" else MAX_ARCHIVE + 1,
            "expired": self.junit_fault == "expired",
            "digest": "sha256:"
            + (
                "0" * 64
                if self.junit_fault == "wrong_digest"
                or (self.junit_fault == "partial_pass_unavailable" and identifier == 105)
                else hashlib.sha256(body).hexdigest()
            ),
            "archive_download_url": "https://unused.invalid/signed-location",
            "workflow_run": {
                "id": RUNS[sha] if self.junit_fault != "wrong_artifact_run" else 999,
                "repository_id": 70,
                "head_repository_id": 70 if self.junit_fault != "wrong_artifact_repo" else 71,
                "head_sha": sha,
            },
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.copy_with(path="", query=None) == httpx.URL(self.blob.origin)
        assert request.headers["authorization"] == "Bearer fixture"
        assert "blob=" not in request.headers.get("cookie", "")
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path.endswith("/check-runs"):
            sha = path.split("/")[2]
            ids = {
                FIRST: [102 if self.step else 101, 103],
                FAILED_MAIN: [104],
                MAIN_SHA: [105, 106],
            }[sha]
            if self.single_check:
                ids = ids[:1]
            checks: list[dict[str, Any]] = []
            for identifier in ids:
                _, name, conclusion, _ = RESULTS[identifier]
                with_annotations = (identifier, self.junit_fault) in {
                    (101, "annotations"),
                    (101, "generic_annotation"),
                    (105, "partial_pass"),
                    (105, "partial_pass_unavailable"),
                } or (identifier == 101 and self.check_gap == "annotations")
                check_row = check(identifier, name, conclusion, sha, int(with_annotations))
                check_row["check_suite"]["id"] = RUNS[sha]
                if self.missing_completion:
                    check_row.pop("completed_at")
                if self.check_gap == "suite":
                    check_row["check_suite"] = None
                if self.junit_fault != "legacy":
                    check_row["app"]["slug"] = "github-actions"
                checks.append(check_row)
            return httpx.Response(200, json={"check_runs": checks, "total_count": len(checks)})
        if path == "/actions/runs":
            suite = request.url.params.get("check_suite_id")
            if not suite:
                return httpx.Response(
                    200, json={"workflow_runs": [self.run(MAIN_SHA), self.run(FAILED_MAIN)]}
                )
            self.lookups.append(f"suite/{suite}")
            runs = [self.run(sha) for sha, run in RUNS.items() if str(run) == suite]
            if self.junit_fault == "rate_limit":
                return httpx.Response(429, headers={"Retry-After": "5"})
            if self.junit_fault == "ambiguous_run":
                runs *= 2
            return httpx.Response(200, json={"workflow_runs": runs, "total_count": len(runs)})
        if re.fullmatch(r"/actions/jobs/[0-9]+", path):
            self.lookups.append(path)
            return self.own_job(int(path.split("/")[3]))
        if path.endswith("/jobs"):
            self.lookups.append(path)
            run, attempt = (int(path.split("/")[index]) for index in (3, 5))
            ids = [
                identifier
                for identifier, (sha, _, _, _) in RESULTS.items()
                if RUNS[sha] == run and self.attempts[identifier] == attempt
            ]
            jobs = [self.job_row(identifier) for identifier in ids]
            if self.junit_fault == "duplicate_name":
                jobs[1]["name"] = jobs[0]["name"]
            if self.junit_fault == "listed_name_differs":
                jobs[0]["name"] += "-listed"
            if self.junit_fault == "listed_outcome_differs":
                jobs[0]["conclusion"] = "success"
            if self.junit_fault == "duplicate_job_ids":
                jobs[1] = dict(jobs[0])
            if self.junit_fault == "wrong_attempt":
                jobs[0]["run_attempt"] = attempt + 1
            if self.junit_fault == "listed_without_attempt":
                for job in jobs:
                    del job["run_attempt"]
            return httpx.Response(
                200,
                json={
                    "jobs": jobs,
                    "total_count": len(jobs) + int(self.junit_fault == "truncated_jobs"),
                },
            )
        if path.endswith("/artifacts"):
            self.lookups.append(path)
            run = int(path.split("/")[3])
            offered: dict[str, int] = {}
            for identifier, (sha, display_name, _, _) in RESULTS.items():
                if RUNS[sha] == run:
                    attempt = self.attempts[identifier]
                    name_hash = hashlib.sha256(display_name.encode()).hexdigest()
                    offered[f"plotroom-junit-{run}-{attempt}-{name_hash}"] = identifier
            # A completed run's artifacts are listed whole; a live run's are asked by name.
            name = request.url.params.get("name")
            names = list(offered) if name is None else [name]
            assert all(name in offered for name in names)
            artifacts = (
                []
                if self.junit_fault == "missing"
                else [self.artifact(offered[name], name) for name in names]
            )
            if self.junit_fault == "duplicate_artifact":
                artifacts *= 2
            return httpx.Response(200, json={"artifacts": artifacts, "total_count": len(artifacts)})
        if path.endswith("/zip"):
            identifier = int(path.split("/")[3])
            location = (
                "http://127.0.0.1:1/unsafe"
                if self.junit_fault == "unsafe_redirect"
                else f"{self.blob.origin}/blob/{identifier}?sig={PRIVATE_MARKER}"
            )
            return httpx.Response(
                302, headers={"Location": location, "Set-Cookie": "api=secret-fixture; Path=/"}
            )
        if path == "/check-runs/101/annotations":
            if self.check_gap == "annotations":
                return httpx.Response(502)
            title = "" if self.junit_fault == "generic_annotation" else "module::test_same"
            return httpx.Response(200, json=[annotation("tests/test_same.py", title)])
        if path == "/check-runs/105/annotations":
            return httpx.Response(200, json=[passed_test("tests/test_other.py", "test_other")])
        if path == "/pulls/4/files":
            return httpx.Response(
                200, json=[{"filename": "tests/test_same.py", "status": "modified"}]
            )
        return super().handle(
            httpx.Request(
                request.method,
                request.url.copy_with(scheme="https", host="api.github.com", port=None),
                headers=request.headers,
                content=request.content,
            )
        )


@pytest.mark.parametrize(
    "fault", ["", "skipped_success", "skipped_same_head", "fork", "partial_pass"]
)
async def test_poll_junit_patterns_survive_restart(
    tmp_path: Path, blob: ArchiveServer, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    fixture = JUnitFixture(blob, fault)
    clock = FixedClock()
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    api = GitHubReadClient(blob.origin, REPO)
    caplog.set_level(logging.INFO, "httpx")
    expected: dict[int, tuple[str, str | None]] = {
        101: ("same_head_pass", "module::test_same"),
        103: ("pr_unchanged_test", "module::test_outside"),
        104: ("main_unchanged_test_pass", "module::test_main"),
    }
    if fault == "fork":
        expected[101] = ("same_head_pass", None)
        del expected[103]
    elif fault == "skipped_same_head":
        del expected[101]
    elif fault == "skipped_success":
        del expected[104]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(fixture.handle),
        cookies={"provider": "secret-fixture"},
        headers={"X-Provider-Credential": "secret-fixture"},
    ) as client:
        for restart in (False, True):
            store = SqliteStore("demo", tmp_path)
            await store.migrate()
            ledger = Ledger(
                store, build_catalog(github_repository=REPO), clock, github_repository=REPO
            )
            ledger.start()
            try:
                puller = GitHubPoller(
                    ledger, clock, REPO, credential, PullRequestFetcher(blob.origin, REPO), 1
                )
                details = GitHubDetailPoller(ledger, clock, api, credential)
                if not restart:
                    await puller.poll(client)
                    await details.poll(client)
                    fixture.step = 1
                await details.poll(client)
                if fault == "partial_pass":
                    main_checks = await ledger.github_resource(REPO, CHECKS, MAIN_SHA)
                    assert main_checks is not None
                    recovered = next(check for check in main_checks.records if check.key == "105")
                    assert recovered.details["passed_tests"] == [
                        {"path": "tests/test_other.py", "test_id": "test_other"},
                        {"path": "tests/test_main.py", "test_id": "module::test_main"},
                    ]
                _, items = await ledger.read_next("clerk", 0, 100)
                flakes = [item for item in items if item.kind == "flake_candidate"]
                assert len(flakes) == (0 if restart else len(expected))
                for item in flakes:
                    await ledger.execute("clerk", "ack", item.id, {"item": item.id})
                events = await store.events_after(0)
            finally:
                await ledger.stop()
                await store.close()
    evidence = [event for event in events if event.kind == FLAKE_EVENT]
    assert len(evidence) == len(expected)
    assert {
        event.fields["check_id"]: (event.fields["pattern"], event.fields.get("test_id"))
        for event in evidence
    } == expected
    assert all(event.body == ("x" * 500 if "test_id" in event.fields else "") for event in evidence)
    assert sum(event.kind == MAIN_FLAKE_EVENT for event in events) == int(104 in expected)
    identifiers = (104, 105) if fault == "fork" else (101, 102, 103, 104, 105)
    assert sorted(httpx.URL(target).path for target in blob.downloads) == [
        f"/blob/{identifier}" for identifier in identifiers
    ]
    assert ("/actions/runs/300/artifacts" in fixture.lookups) == (fault != "fork")
    assert PRIVATE_MARKER not in caplog.text
    assert PRIVATE_MARKER.encode() not in await asyncio.to_thread((tmp_path / "demo.db").read_bytes)


# Refusals a later read could change: re-read after JUNIT_UNAVAILABLE_REFRESHES polls.
TEMPORARY_FAULTS = [
    "ambiguous_run",
    "wrong_suite",
    "job_unavailable",
    "null_run_head",
    "future_attempt",
    "carried_over",
    "wrong_attempt",
    "listed_name_differs",
    "listed_outcome_differs",
    "duplicate_job_ids",
    "wrong_outcome",
    "truncated_jobs",
    "duplicate_artifact",
    "wrong_name",
    "wrong_artifact_run",
    "wrong_artifact_repo",
    "wrong_digest",
    "unsafe_redirect",
    "redirect",
    "oversized_body",
    "truncated_body",
    "encoded",
]
# Refusals resting on data no later read can change: kept as final, never read again.
FINAL_FAULTS = [
    "wrong_head",
    "not_a_job",
    "wrong_job_id",
    "wrong_job_link",
    "wrong_job_run",
    "wrong_job_head",
    "duplicate_name",
    "empty_name",
    "too_many_jobs",
    "expired",
    "size_limit",
    "invalid_report",
    "undecodable_report",
]
DOWNLOADED_FAULTS = {
    "wrong_digest",
    "redirect",
    "oversized_body",
    "truncated_body",
    "encoded",
    "invalid_report",
    "undecodable_report",
}


@pytest.mark.parametrize(
    "fault", [*TEMPORARY_FAULTS, *FINAL_FAULTS, "fork", "missing", "legacy", "annotations"]
)
async def test_only_known_absence_or_annotations_preserve_fallback(
    blob: ArchiveServer, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    fixture = JUnitFixture(blob, fault, single_check=True)
    blob.fault = fault
    if fault in {"too_many_jobs", "duplicate_job_ids"}:
        # A repeated job is refused as a faulty read before it counts toward the limit.
        monkeypatch.setattr(junit_adapter, "MAX_JOBS", 1)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST)
    details = result.records[0].details
    if fault in {"missing", "legacy", "fork"}:
        assert details["annotations"] == []
    elif fault == "annotations":
        assert details["annotations"][0]["test_id"] == "module::test_same"
    else:
        # The lookup failed: the annotations already read are kept, and the state says so.
        assert details["annotations"] == []
        final = fault in FINAL_FAULTS
        assert details["junit_state"] == ("unreadable" if final else "unavailable")
        assert ("junit_unavailable_remaining" in details) is not final
        assert details["junit_failure"]
        assert ("JUnitFinal" in details["junit_failure"]) is final
        assert "blob/" not in details["junit_failure"]
    assert "junit_evidence" not in details
    if fault in {"annotations", "legacy"}:
        assert not fixture.lookups
    if fault == "fork":
        assert fixture.lookups == ["suite/300"]
    if fault in DOWNLOADED_FAULTS:
        assert len(blob.downloads) == 1
    else:
        assert not blob.downloads


@pytest.mark.parametrize("fault", FINAL_FAULTS)
async def test_a_final_cause_is_kept_logged_once_and_never_read_again(
    blob: ArchiveServer,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    fixture = JUnitFixture(blob, fault, single_check=True)
    blob.fault = fault
    if fault in {"too_many_jobs", "duplicate_job_ids"}:
        # A repeated job is refused as a faulty read before it counts toward the limit.
        monkeypatch.setattr(junit_adapter, "MAX_JOBS", 1)
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return fixture.handle(request)

    api = GitHubReadClient(blob.origin, REPO)
    observed: GitHubResource | None = None
    cause = ""
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for poll in range(2 * (max(JUNIT_MISS_REFRESHES, JUNIT_UNAVAILABLE_REFRESHES) + 1)):
            requested.clear()
            budget = JUnitBudget()
            observed = await fetch_checks(
                api,
                client,
                "fixture",
                FIRST,
                observed,
                junit_budget=budget,
                allow_junit_lookup=poll % 2 == 0,
            )
            details = observed.records[0].details
            assert details["junit_state"] == "unreadable"
            assert "junit_unavailable_remaining" not in details
            assert "junit_evidence" not in details
            assert details["annotations"] == []
            if poll == 0:
                cause = details["junit_failure"]
                assert "JUnitFinal" in cause
                assert budget.attempts_left == JUnitBudget().attempts_left - 1
            else:
                # Only the check list is read: the final state costs no request and no budget.
                assert details["junit_failure"] == cause
                assert requested == [f"/repos/{REPO}/commits/{FIRST}/check-runs"]
                assert budget.attempts_left == JUnitBudget().attempts_left
    said = [r.getMessage() for r in caplog.records if r.name == "plotroom.adapters.github.ci"]
    assert len(said) == 1
    assert cause.split(", at ")[0] in said[0]
    assert len(blob.downloads) == int(fault in DOWNLOADED_FAULTS)


@pytest.mark.parametrize("gap", ["suite", "annotations"])
async def test_a_poll_that_cannot_read_the_check_keeps_its_final_cause(
    blob: ArchiveServer, caplog: pytest.LogCaptureFixture, gap: str
) -> None:
    fixture = JUnitFixture(blob, "not_a_job", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        observed = await fetch_checks(api, client, "fixture", FIRST)
        cause = observed.records[0].details["junit_failure"]
        assert observed.records[0].details["junit_state"] == "unreadable"
        looked_up = fixture.lookups.copy()
        # One poll with incomplete metadata, or with unreadable annotations, then whole ones.
        fixture.check_gap = gap
        observed = await fetch_checks(api, client, "fixture", FIRST, observed)
        fixture.check_gap = ""
        for _ in range(JUNIT_UNAVAILABLE_REFRESHES + 2):
            observed = await fetch_checks(api, client, "fixture", FIRST, observed)
            details = observed.records[0].details
            assert details["junit_state"] == "unreadable"
            assert details["junit_failure"] == cause
        assert fixture.lookups == looked_up
    said = [r.getMessage() for r in caplog.records if r.name == "plotroom.adapters.github.ci"]
    assert len(said) == 1


async def test_a_final_state_is_read_again_when_the_check_changes(blob: ArchiveServer) -> None:
    fixture = JUnitFixture(blob, "not_a_job", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        final = await fetch_checks(api, client, "fixture", FIRST)
        assert final.records[0].details["junit_state"] == "unreadable"
        # A different check suite is a different identity: the old refusal says nothing of it.
        record = final.records[0]
        moved = GitHubRecord(
            record.key,
            record.kind,
            record.fields,
            details={**record.details, "suite_id": RUNS[FIRST] + 1},
            fact=record.fact,
        )
        fixture.junit_fault = ""
        current = await fetch_checks(
            api, client, "fixture", FIRST, GitHubResource((moved,), attributes=final.attributes)
        )
    assert current.records[0].details["junit_evidence"] is True


@pytest.mark.parametrize("early", [True, False])
async def test_a_run_re_run_many_times_reads_only_its_checks_own_attempt(
    blob: ArchiveServer, early: bool
) -> None:
    requests: dict[int, list[str]] = {}
    for attempts in (6, 50):
        fixture = JUnitFixture(blob, single_check=True)
        fixture.run_attempt = attempts
        own = 1 if early else attempts
        fixture.attempts[101] = own
        requested: list[str] = []

        def handle(
            request: httpx.Request,
            fixture: JUnitFixture = fixture,
            requested: list[str] = requested,
        ) -> httpx.Response:
            requested.append(request.url.raw_path.decode())
            return fixture.handle(request)

        api = GitHubReadClient(blob.origin, REPO)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            result = await fetch_checks(api, client, "fixture", FIRST)
        details = result.records[0].details
        assert details["junit_evidence"] is True
        assert details["annotations"][0]["test_id"] == "module::test_same"
        assert [path for path in requested if "/attempts/" in path] == [
            f"/repos/{REPO}/actions/runs/300/attempts/{own}/jobs?per_page=100&page=1"
        ]
        # A completed run's artifacts are listed once, and the report is found by its name.
        assert f"/repos/{REPO}/actions/runs/300/artifacts?per_page=100&page=1" in requested
        requests[attempts] = [
            path.replace(f"/attempts/{own}/", "/attempts/N/").replace(
                f"plotroom-junit-300-{own}-", "plotroom-junit-300-N-"
            )
            for path in requested
        ]
    assert requests[6] == requests[50]
    assert len(blob.downloads) == 2


def slowed(
    fixture: JUnitFixture,
    requested: list[list[str]],
    *,
    jobs: float,
    artifacts: float = 0.0,
    location: float = 0.0,
) -> Any:
    """Serve the fixture with a slow attempt job list, artifacts read and artifact location,
    logging each poll."""

    async def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested[-1].append(request.url.raw_path.decode())
        if "/attempts/" in path:
            await asyncio.sleep(jobs)
        elif path.endswith("/artifacts"):
            await asyncio.sleep(artifacts)
        elif path.endswith("/zip"):
            await asyncio.sleep(location)
        return fixture.handle(request)

    return handle


async def test_a_lookup_cut_off_after_the_attempt_list_resumes_at_the_artifact(
    blob: ArchiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(junit_adapter, "STEP_SECONDS", 2.0, raising=False)
    fixture = JUnitFixture(blob, single_check=True)
    requested: list[list[str]] = []
    handle = slowed(fixture, requested, jobs=0.0, location=0.9)
    api = GitHubReadClient(blob.origin, REPO)
    observed: GitHubResource | None = None
    cache = JUnitCache()
    budgets = [JUnitBudget(seconds_left=0.5), JUnitBudget()]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for budget in budgets:
            requested.append([])
            observed = await fetch_checks(
                api, client, "fixture", FIRST, observed, junit_budget=budget, junit_cache=cache
            )
            if budget is budgets[0]:
                details = observed.records[0].details
                assert details["junit_state"] == "retry_deferred"
                assert details["junit_job"] == {"run": 300, "attempt": 1, "name": "same-head"}
                assert budget.cut_off == 1
    assert observed is not None
    assert observed.records[0].details["junit_evidence"] is True
    assert any("/attempts/" in path for path in requested[0])
    # The next poll starts at the artifact: neither the job nor its attempt's list again.
    assert not [path for path in requested[1] if "/actions/jobs/" in path or "/attempts/" in path]


async def test_a_list_a_check_contradicts_is_not_kept(blob: ArchiveServer) -> None:
    fixture = JUnitFixture(blob, "listed_name_differs", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    cache = JUnitCache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST, junit_cache=cache)
    assert result.records[0].details["junit_state"] == "unavailable"
    # The listing may yet catch up, so the retry after the cooldown reads it again.
    assert not cache.jobs
    assert fixture.lookups.count("/actions/runs/300/attempts/1/jobs") == 1


async def test_without_the_pollers_cache_a_whole_poll_cut_off_is_a_failure(
    blob: ArchiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A job read kept nowhere a later poll finds it is no progress.
    monkeypatch.setattr(junit_adapter, "STEP_SECONDS", 1.4, raising=False)
    fixture = JUnitFixture(blob, single_check=True)
    handle = slowed(fixture, [[]], jobs=0.7)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await fetch_checks(
            api, client, "fixture", FIRST, junit_budget=JUnitBudget(seconds_left=0.5)
        )
    assert result.records[0].details["junit_state"] == "unavailable"


async def test_a_slow_attempt_list_resolves_over_later_polls(
    blob: ArchiveServer, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The list alone outlasts the old whole-lookup cap; each read now has its own bound, and
    # the list with the artifacts read outlasts one poll's budget. Wide margins: the sleeps
    # only ever make a read slower.
    monkeypatch.setattr(ci_adapter, "MAX_JUNIT_LOOKUP_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(junit_adapter, "STEP_SECONDS", 2.0, raising=False)
    requests: dict[int, list[str]] = {}
    for attempts in (6, 50):
        fixture = JUnitFixture(blob, single_check=True)
        fixture.run_attempt = attempts
        fixture.attempts[101] = attempts
        requested: list[list[str]] = []
        handle = slowed(fixture, requested, jobs=0.7, artifacts=0.9)
        api = GitHubReadClient(blob.origin, REPO)
        observed: GitHubResource | None = None
        details: dict[str, Any] = {}
        cache = JUnitCache()  # the detail poller's, kept across its polls
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            # A poll that may not look up sits between the two halves.
            for poll, lookup in enumerate((True, False, True)):
                requested.append([])
                observed = await fetch_checks(
                    api,
                    client,
                    "fixture",
                    FIRST,
                    observed,
                    # The first poll's budget cuts the list read; the last has room.
                    junit_budget=JUnitBudget(seconds_left=1.5 if poll == 0 else 8.0),
                    allow_junit_lookup=lookup,
                    junit_cache=cache,
                )
                details = observed.records[0].details
                if poll < 2:
                    # Cut off after the job's own read, which is kept: it waits quietly.
                    assert details["junit_state"] == "retry_deferred"
                    assert "junit_failure" not in details
                    assert "junit_unavailable_remaining" not in details
        assert details["junit_job"] == {"run": 300, "attempt": attempts, "name": "same-head"}
        assert details["junit_evidence"] is True
        assert details["annotations"][0]["test_id"] == "module::test_same"
        assert any("/attempts/" in path for path in requested[0])
        assert not requested[1][1:]  # the poll without a lookup reads only the check list
        # The resolving poll does not read the job again.
        assert not [path for path in requested[2] if "/actions/jobs/" in path]
        requests[attempts] = [
            path.replace(f"/attempts/{attempts}/", "/attempts/N/").replace(
                f"plotroom-junit-300-{attempts}-", "plotroom-junit-300-N-"
            )
            for poll in requested
            for path in poll
        ]
    assert requests[6] == requests[50]
    assert not [r for r in caplog.records if r.name == "plotroom.adapters.github.ci"]


async def test_a_kept_job_outlasts_a_poll_without_the_suite_or_completion(
    blob: ArchiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(junit_adapter, "STEP_SECONDS", 2.0, raising=False)
    fixture = JUnitFixture(blob, single_check=True)
    requested: list[list[str]] = []
    handle = slowed(fixture, requested, jobs=0.7, artifacts=0.9)
    api = GitHubReadClient(blob.origin, REPO)
    observed: GitHubResource | None = None
    cache = JUnitCache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for poll in range(3):
            requested.append([])
            fixture.check_gap = "suite" if poll == 1 else ""
            fixture.missing_completion = poll == 1
            observed = await fetch_checks(
                api,
                client,
                "fixture",
                FIRST,
                observed,
                junit_budget=JUnitBudget(seconds_left=1.5 if poll == 0 else 8.0),
                junit_cache=cache,
            )
    assert observed is not None
    assert observed.records[0].details["junit_job"]["attempt"] == 1
    assert observed.records[0].details["junit_evidence"] is True
    # The job's own read, kept from the first poll, is not repeated.
    assert [path for path in requested[0] if "/actions/jobs/" in path]
    assert not [path for path in requested[2] if "/actions/jobs/" in path]


async def test_a_refused_read_is_not_replaced_by_a_list_after_its_cooldown(
    blob: ArchiveServer,
) -> None:
    fixture = JUnitFixture(blob, "listed_name_differs")
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        waiting = await fetch_checks(api, client, "fixture", FIRST, allow_junit_lookup=False)
        # 101's direct read was refused and its cooldown has just ended; 103 waits for a first
        # read, so its lookup lists attempt 1 before 101's turn.
        refused, sibling = waiting.records
        refused = replace(
            refused,
            details={
                **refused.details,
                "junit_state": "unavailable",
                "junit_failure": "JUnitEvidenceError, inconsistent",
                "junit_unavailable_remaining": 0,
            },
        )
        observed = await fetch_checks(
            api, client, "fixture", FIRST, replace(waiting, records=(refused, sibling))
        )
    own, other = (record.details for record in observed.records)
    assert other["junit_evidence"] is True
    assert "/actions/jobs/101" in fixture.lookups
    assert own["junit_state"] == "unavailable"
    assert "junit_job" not in own


@pytest.mark.parametrize("case", ["whole_poll", "late", "slow_read"])
async def test_only_a_lookup_cut_off_by_the_poll_waits_quietly(
    blob: ArchiveServer,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    monkeypatch.setattr(
        junit_adapter, "STEP_SECONDS", 0.3 if case == "slow_read" else 1.4, raising=False
    )
    fixture = JUnitFixture(blob, single_check=True)
    requested: list[list[str]] = [[]]
    handle = slowed(fixture, requested, jobs=0.7)
    if case == "late":
        # Another lookup already spent most of this poll.
        budget = JUnitBudget(seconds_left=2.0)
        budget.seconds_left = 0.5
    else:
        budget = JUnitBudget(seconds_left=0.5 if case == "whole_poll" else 8.0)
    api = GitHubReadClient(blob.origin, REPO)
    cache = JUnitCache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await fetch_checks(
            api, client, "fixture", FIRST, junit_budget=budget, junit_cache=cache
        )
        if case == "whole_poll":
            # The first whole poll kept the job's own read, so it waits; the next whole poll
            # adds nothing to it, and that is a failure.
            assert result.records[0].details["junit_state"] == "retry_deferred"
            result = await fetch_checks(
                api,
                client,
                "fixture",
                FIRST,
                result,
                junit_budget=JUnitBudget(seconds_left=0.5),
                junit_cache=cache,
            )
    details = result.records[0].details
    said = [r.getMessage() for r in caplog.records if r.name == "plotroom.adapters.github.ci"]
    assert "junit_job" not in details
    if case == "late":
        # It had no fair turn: it waits, without a cause or a cooldown, and the poll counts it.
        assert details["junit_state"] == "retry_deferred"
        assert "junit_failure" not in details
        assert not said
        assert budget.cut_off == 1
    else:
        # A whole poll that verified nothing, or a read over its own bound, is a failure.
        assert details["junit_state"] == "unavailable"
        assert details["junit_unavailable_remaining"] == JUNIT_UNAVAILABLE_REFRESHES
        assert details["junit_failure"].startswith("TimeoutError")
        assert len(said) == 1


@pytest.mark.parametrize(
    "case", ["", "same_poll", "listed_name_differs", "listed_without_attempt", "live"]
)
async def test_one_attempt_list_attributes_the_checks_it_lists(
    blob: ArchiveServer, case: str
) -> None:
    fixture = JUnitFixture(blob, case if case not in {"live", "same_poll"} else "")
    if case == "live":
        fixture.run_status = "in_progress"
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        if case == "same_poll":
            # Check 103's lookup comes after 101's read the list: its own job is not read.
            result = await fetch_checks(api, client, "fixture", FIRST)
            assert all(record.details["junit_evidence"] is True for record in result.records)
            assert "/actions/jobs/101" in fixture.lookups
            assert "/actions/jobs/103" not in fixture.lookups
            assert fixture.lookups.count("/actions/runs/300/attempts/1/jobs") == 1
            return
        # One lookup: check 101 lists attempt 1, which also has check 103.
        first = await fetch_checks(
            api, client, "fixture", FIRST, junit_budget=JUnitBudget(attempts_left=1)
        )
        own, sibling = (record.details for record in first.records)
        assert sibling["junit_state"] == "deferred"
        if case == "listed_name_differs":
            # 101's direct read contradicts its listed row, a temporary refusal: the list
            # does not stand in for that read. 103's row agrees with everything.
            assert own["junit_state"] == "unavailable"
            assert "junit_job" not in own
            assert sibling["junit_job"] == {"run": 300, "attempt": 1, "name": "outside-files"}
            return
        assert own["junit_evidence"] is True
        if case:
            # A row without its own attempt, or a list that can still grow, proves nothing.
            assert "junit_job" not in sibling
            assert ("junit_job" in own) == (case != "live")
            return
        assert own["junit_job"] == {"run": 300, "attempt": 1, "name": "same-head"}
        assert sibling["junit_job"] == {"run": 300, "attempt": 1, "name": "outside-files"}
        fixture.lookups.clear()
        second = await fetch_checks(
            api, client, "fixture", FIRST, first, junit_budget=JUnitBudget(attempts_left=1)
        )
    assert second.records[1].details["junit_evidence"] is True
    assert fixture.lookups == ["suite/300", "/actions/runs/300/artifacts"]


@pytest.mark.parametrize("superseded", [False, True])
@pytest.mark.parametrize("missing_completion", [False, True])
async def test_finished_attempt_without_a_report_is_final(
    blob: ArchiveServer, superseded: bool, missing_completion: bool
) -> None:
    fixture = JUnitFixture(blob, "missing", single_check=True)
    fixture.missing_completion = missing_completion
    if superseded:
        fixture.run_status = "in_progress"
        fixture.run_attempt = 3
        fixture.attempts.update({101: 2, 102: 3})
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST)
        assert fixture.lookups == (
            [
                "suite/300",
                "/actions/jobs/101",
                f"/actions/runs/300/attempts/{fixture.attempts[101]}/jobs",
                "/actions/runs/300/artifacts",
            ]
            if superseded
            # A completed run with no report at all answers for its checks in one read.
            else ["suite/300", "/actions/runs/300/artifacts"]
        )
        fixture.lookups.clear()
        for poll in range(JUNIT_MISS_REFRESHES + 2):
            details = result.records[0].details
            assert details["annotations"] == []
            assert details["junit_state"] == "no_report"
            assert "junit_miss_remaining" not in details
            assert "junit_failure" not in details
            # A failed check-list refresh can leave complete records in an incomplete resource.
            previous = replace(result, complete=False) if poll == 0 else result
            fixture.check_gap = "suite" if poll == 1 else ""
            fixture.missing_completion = missing_completion or poll == 1
            result = await fetch_checks(api, client, "fixture", FIRST, previous)
        assert not fixture.lookups
    assert not blob.downloads


@pytest.mark.parametrize("reports", [False, True])
@pytest.mark.parametrize("missing_completion", [False, True])
async def test_a_check_of_an_ended_attempt_is_answered_while_its_run_waits(
    blob: ArchiveServer, reports: bool, missing_completion: bool
) -> None:
    # The run's latest attempt (3) began an hour after the checks completed and waits in the queue:
    # the checks ran in an earlier attempt, which has ended.
    fixture = JUnitFixture(blob, "" if reports else "missing")
    fixture.run_status, fixture.run_attempt = "queued", 3
    fixture.run_started_at = "2026-11-22T13:00:00Z"
    fixture.missing_completion = missing_completion
    api = GitHubReadClient(blob.origin, REPO)
    budget = JUnitBudget(attempts_left=1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(
            api, client, "fixture", FIRST, junit_budget=budget, now=START + timedelta(hours=1)
        )
    states = [record.details.get("junit_state") for record in result.records]
    if missing_completion:
        # With no completion time the attempt is not known to have ended: the check's own job is
        # read and its artifact asked by name, as for any live run, and the second check waits.
        assert fixture.lookups[:2] == ["suite/300", "/actions/jobs/101"]
        assert states[1] == "deferred"
        return
    if not reports:
        # One run read and one artifact listing answer for both checks, with one lookup.
        assert states == ["no_report", "no_report"]
        assert fixture.lookups == ["suite/300", "/actions/runs/300/artifacts"]
        assert budget.attempts_left == 0
        return
    # The run holds reports: each check takes the per-check path, from the one listing.
    assert result.records[0].details["junit_evidence"] is True
    assert fixture.lookups[:3] == ["suite/300", "/actions/runs/300/artifacts", "/actions/jobs/101"]
    assert len(blob.downloads) == 1


@pytest.mark.parametrize("missing_completion", [False, True])
@pytest.mark.parametrize(
    ("started", "hours", "stalled"),
    [
        ("2026-11-22T11:00:00Z", STALLED_RUN_HOURS + 1, True),
        ("2026-11-22T11:00:00Z", STALLED_RUN_HOURS - 1, False),
        ("not a time", STALLED_RUN_HOURS + 1, False),
        ("2026-11-22T11:00:00", STALLED_RUN_HOURS + 1, False),  # no offset
        (None, STALLED_RUN_HOURS + 1, False),
    ],
)
async def test_a_live_attempt_past_the_limit_is_final_and_said_once_a_run(
    blob: ArchiveServer,
    caplog: pytest.LogCaptureFixture,
    started: str | None,
    hours: int,
    stalled: bool,
    missing_completion: bool,
) -> None:
    # The checks completed at noon in the run's latest attempt, which began an hour before and
    # has not completed. A check with no completion time is never taken as stalled.
    fixture = JUnitFixture(blob, "missing")
    fixture.run_status = "queued"
    fixture.run_started_at = started
    fixture.missing_completion = missing_completion
    stalled = stalled and not missing_completion
    api = GitHubReadClient(blob.origin, REPO)
    now = START + timedelta(hours=hours)
    budget = JUnitBudget(attempts_left=1 if stalled else 8)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST, junit_budget=budget, now=now)
        said = [r.getMessage() for r in caplog.records if r.name == "plotroom.adapters.github.ci"]
        if not stalled:
            assert [record.details["junit_state"] for record in result.records] == [
                "pending",
                "pending",
            ]
            assert not said
            return
        # One charged lookup, the run read and its artifact listing with no report in it, decides
        # for every check of the run.
        assert fixture.lookups == ["suite/300", "/actions/runs/300/artifacts"]
        assert budget.attempts_left == 0
        cause = (
            f"JUnitRunStalled, Actions run 300 is queued since 2026-11-22T11:00:00Z, over "
            f"{STALLED_RUN_HOURS} hours, at junit.py:"
        )
        for record in result.records:
            assert record.details["junit_state"] == "unreadable"
            assert record.details["junit_final"].startswith(cause)
            assert record.details["junit_failure"] == record.details["junit_final"]
        assert len(said) == 1
        assert cause in said[0]
        # The final state is carried: no later poll reads or says it again.
        fixture.lookups.clear()
        caplog.clear()
        later = await fetch_checks(api, client, "fixture", FIRST, result, now=now)
    assert [record.details["junit_state"] for record in later.records] == ["unreadable"] * 2
    assert not fixture.lookups
    assert not [r for r in caplog.records if r.name == "plotroom.adapters.github.ci"]


async def test_a_report_uploaded_in_a_stalled_run_is_still_read(blob: ArchiveServer) -> None:
    # The run's latest attempt has waited past the limit, but both checks' reports were uploaded:
    # a stall stops only the wait for a missing report.
    fixture = JUnitFixture(blob)
    fixture.run_status = "queued"
    fixture.run_started_at = "2026-11-22T11:00:00Z"
    api = GitHubReadClient(blob.origin, REPO)
    now = START + timedelta(hours=STALLED_RUN_HOURS + 1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST, now=now)
    for record in result.records:
        assert record.details["junit_evidence"] is True
        assert "junit_final" not in record.details
    assert len(blob.downloads) == 2


@pytest.mark.parametrize("cooldowns", [True, False])
async def test_a_read_without_cooldowns_looks_up_a_recent_miss_again(
    blob: ArchiveServer, cooldowns: bool
) -> None:
    fixture = JUnitFixture(blob, "missing", single_check=True)
    fixture.run_status = "in_progress"
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        missed = await fetch_checks(api, client, "fixture", FIRST)
        assert missed.records[0].details["junit_miss_remaining"] == JUNIT_MISS_REFRESHES
        fixture.lookups.clear()
        again = await fetch_checks(api, client, "fixture", FIRST, missed, junit_cooldowns=cooldowns)
    assert again.records[0].details["junit_state"] == "pending"
    # The held pass rations its visits, so it does not wait out the miss's cooldown.
    assert bool(fixture.lookups) is not cooldowns


@pytest.mark.parametrize("state", ["deferred", "retry_deferred", "unavailable"])
async def test_held_merged_pull_catches_up_on_its_next_read(
    tmp_path: Path, blob: ArchiveServer, state: str
) -> None:
    fixture = JUnitFixture(blob, "missing")
    api = GitHubReadClient(blob.origin, REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    clock = FixedClock()
    observed = ObservedPull(4, "worker", FIRST, REPO, "merged", NOW, "")
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        deferred = await fetch_checks(api, client, "fixture", FIRST, allow_junit_lookup=False)
        row, second = deferred.records
        # Legacy verified misses carried a countdown without a JUnit state.
        second_details = second.details.copy()
        del second_details["junit_state"], second_details["junit_deferred_polls"]
        second_details["junit_miss_remaining"] = JUNIT_MISS_REFRESHES
        checks = replace(
            deferred,
            records=(
                replace(row, details={**row.details, "junit_state": state}),
                replace(second, details=second_details),
            ),
        )
        for restart in (False, True):
            store = SqliteStore("demo", tmp_path)
            await store.migrate()
            ledger = Ledger(
                store, build_catalog(github_repository=REPO), clock, github_repository=REPO
            )
            ledger.start()
            try:
                if not restart:
                    await ledger.run(
                        "system", lambda uow: apply_pull_poll(uow, REPO, None, (observed,), NOW)
                    )
                else:
                    assert not await ledger.github_pull_targets(REPO)
                    held = await ledger.github_held_pull_targets(REPO)
                    assert [pull.number for pull in held] == [4]
                    previous = await ledger.github_resource(REPO, CHECKS, FIRST)
                    checks = await fetch_checks(api, client, "fixture", FIRST, previous)
                await ledger.run(
                    "system",
                    lambda uow, checks=checks: apply_resource(
                        uow, REPO, CHECKS, FIRST, checks, NOW
                    ),
                )
                pull = await ledger.pull_request(REPO, 4)
                assert pull is not None
                poller = GitHubDetailPoller(ledger, clock, api, credential)
                await poller._record_pull_attempt(pull, True)  # pyright: ignore[reportPrivateUsage]
                cursor = await ledger.fetch_cursor(REPO, "pull_details/4")
                assert cursor is not None
                if restart:
                    assert not await ledger.github_pull_targets(REPO)
                    assert not await ledger.github_held_pull_targets(REPO)
                    assert [row.details["junit_state"] for row in checks.records] == [
                        "no_report",
                        "no_report",
                    ]
                else:
                    assert cursor.watermark == f"{JUNIT_WAIT}1"
            finally:
                await ledger.stop()
                await store.close()


async def test_gate_only_checks_skip_junit_and_provider_limit_propagates(
    blob: ArchiveServer,
) -> None:
    fixture = JUnitFixture(blob, "rate_limit", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST, include_junit=False)
        assert result.records[0].details["annotations"] == []
        assert not fixture.lookups
        with pytest.raises(GitHubRateLimited, match="GitHub rate limit"):
            await fetch_checks(api, client, "fixture", FIRST)
    assert not blob.downloads


async def test_junit_does_not_replace_a_later_structured_annotation(blob: ArchiveServer) -> None:
    fixture = JUnitFixture(blob, "generic_annotation", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        first = await fetch_checks(api, client, "fixture", FIRST)
        details = first.records[0].details
        assert details["junit_evidence"] is True
        assert details["annotations"][0]["test_id"] == "module::test_same"
        fixture.junit_fault = "annotations"
        observed = await fetch_checks(api, client, "fixture", FIRST, first)
        details = observed.records[0].details
        assert "junit_evidence" not in details
        assert details["annotation_count"] == 1
        assert details["annotations"][0]["test_id"] == "module::test_same"
    assert len(blob.downloads) == 1


@pytest.mark.parametrize("run_status", ["queued", "in_progress"])
@pytest.mark.parametrize("missing_completion", [False, True])
async def test_a_missing_report_is_retried_while_the_attempt_is_active(
    blob: ArchiveServer, run_status: str, missing_completion: bool
) -> None:
    fixture = JUnitFixture(blob, "missing", single_check=True)
    fixture.run_status = run_status
    fixture.missing_completion = missing_completion
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        absent = await fetch_checks(api, client, "fixture", FIRST)
        assert absent.records[0].details["annotations"] == []
        assert absent.records[0].details["junit_state"] == "pending"
        looked_up = fixture.lookups.copy()
        fixture.junit_fault = "job_unavailable"
        for remaining in reversed(range(JUNIT_MISS_REFRESHES)):
            fixture.missing_completion = missing_completion or remaining == JUNIT_MISS_REFRESHES - 1
            absent = await fetch_checks(api, client, "fixture", FIRST, absent)
            assert absent.records[0].details["annotations"] == []
            assert absent.records[0].details["junit_state"] == "pending"
            assert absent.records[0].details["junit_miss_remaining"] == remaining
            assert fixture.lookups == looked_up
        fixture.missing_completion = False
        unavailable = await fetch_checks(api, client, "fixture", FIRST, absent)
        assert unavailable.records[0].details["junit_state"] == "unavailable"
        assert unavailable.records[0].details["annotations"] == []
        fixture.junit_fault = ""
        looked_up = fixture.lookups.copy()
        for _ in range(JUNIT_UNAVAILABLE_REFRESHES):
            unavailable = await fetch_checks(api, client, "fixture", FIRST, unavailable)
            assert unavailable.records[0].details["junit_state"] == "unavailable"
            assert fixture.lookups == looked_up
            assert not blob.downloads
        available = await fetch_checks(api, client, "fixture", FIRST, unavailable)
        assert available.records[0].details["junit_evidence"] is True
        assert available.records[0].details["annotations"][0]["test_id"] == "module::test_same"
    assert len(blob.downloads) == 1


async def test_an_annotation_gap_keeps_an_active_attempt_eligible_for_retry(
    blob: ArchiveServer,
) -> None:
    fixture = JUnitFixture(blob, "missing", single_check=True)
    fixture.run_status = "in_progress"
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST)
        assert result.records[0].details["junit_state"] == "pending"
        looked_up = fixture.lookups.copy()
        fixture.check_gap = "annotations"
        result = replace(result, complete=False)  # an intervening check-list failure
        for _ in range(2):
            result = await fetch_checks(api, client, "fixture", FIRST, result)
            assert result.records[0].details["junit_state"] == "unavailable"
            assert fixture.lookups == looked_up
        fixture.check_gap = ""
        fixture.run_status = "completed"
        result = await fetch_checks(api, client, "fixture", FIRST, result)
        assert result.records[0].details["junit_state"] == "no_report"


async def test_green_check_without_relevant_failures_skips_junit(blob: ArchiveServer) -> None:
    fixture = JUnitFixture(blob, single_check=True)
    fixture.step = 1
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        result = await fetch_checks(api, client, "fixture", FIRST)
    assert result.records[0].details["passed_tests"] == []
    assert not fixture.lookups
    assert not blob.downloads


async def test_unavailable_junit_preserves_independent_pass_annotations(
    blob: ArchiveServer,
) -> None:
    fixture = JUnitFixture(blob, "partial_pass_unavailable", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        observed = await fetch_checks(api, client, "fixture", MAIN_SHA, recovery_check_ids=(105,))
    assert observed.records[0].details["passed_tests"] == [
        {"path": "tests/test_other.py", "test_id": "test_other"},
    ]
    assert "junit_evidence" not in observed.records[0].details
    assert observed.records[0].details["junit_state"] == "unavailable"
    assert len(blob.downloads) == 1


class RecoveryCheck:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.previous: GitHubResource | None = None
        self.annotations = [{"annotation_level": "warning"}]
        self.count = 1
        self.annotation_reads = 0
        self.missing_metadata: str | None = None
        self.lookup = AsyncMock(side_effect=JUnitFinal("unreadable fixture report"))
        monkeypatch.setattr(JUnitReader, "evidence", self.lookup)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == f"/commits/{MAIN_SHA}/check-runs":
            row = check(105, "test", "success", MAIN_SHA, self.count)
            row["app"]["slug"] = "github-actions"
            if self.missing_metadata is not None:
                del row[self.missing_metadata]
            return httpx.Response(200, json={"check_runs": [row], "total_count": 1})
        assert path == "/check-runs/105/annotations"
        self.annotation_reads += 1
        return httpx.Response(200, json=self.annotations)

    async def poll(self, *, defer: bool = False) -> dict[str, Any]:
        budget = JUnitBudget(seconds_left=0) if defer else JUnitBudget()
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.handle)) as client:
            self.previous = await fetch_checks(
                GitHubReadClient(API, REPO),
                client,
                "fixture",
                MAIN_SHA,
                self.previous,
                recovery_check_ids=(105,),
                junit_budget=budget,
            )
        return self.previous.records[0].details


@pytest.mark.parametrize("scenario", ["unchanged", "incomplete_read", "new_pass_notice"])
async def test_final_recovery_junit_reuses_only_complete_unchanged_annotations(
    monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    fixture = RecoveryCheck(monkeypatch)
    first = await fixture.poll()
    cause = first["junit_final"]
    assert cause.startswith("JUnitFinal, unreadable fixture report")
    assert "passed_tests" not in first

    if scenario == "incomplete_read":
        fixture.count = 2  # the check advertises two rows, but only one arrives
        incomplete = await fixture.poll()
        assert "annotation_count" not in incomplete
        assert "passed_tests" not in incomplete
        assert incomplete["junit_final"] == incomplete["junit_failure"] == cause
        fixture.annotations.append({"annotation_level": "warning"})

    unchanged = await fixture.poll()
    assert "passed_tests" not in unchanged
    assert unchanged["junit_final"] == unchanged["junit_failure"] == cause

    if scenario == "new_pass_notice":
        fixture.count = 2
        fixture.annotations.append(passed_test("tests/test_example.py", "test_recovered"))

    latest = await fixture.poll()
    assert (
        fixture.annotation_reads
        == {"unchanged": 1, "incomplete_read": 3, "new_pass_notice": 2}[scenario]
    )
    assert fixture.lookup.await_count == 1
    assert latest["junit_state"] == "unreadable"
    assert latest["junit_final"] == latest["junit_failure"] == cause
    if scenario == "new_pass_notice":
        assert latest["passed_tests"] == [
            {"path": "tests/test_example.py", "test_id": "test_recovered"}
        ]
    else:
        assert "passed_tests" not in latest


@pytest.mark.parametrize("missing", ["completed_at", "head_sha"])
async def test_recovery_annotation_reuse_requires_complete_check_metadata(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    fixture = RecoveryCheck(monkeypatch)
    await fixture.poll()
    fixture.missing_metadata = missing
    partial = await fixture.poll()
    assert partial["junit_state"] == "unreadable"
    assert "passed_tests" not in partial

    if missing == "head_sha":
        fixture.missing_metadata = None
    fixture.annotations = [passed_test("tests/test_example.py", "test_recovered")]
    latest = await fixture.poll()
    assert fixture.annotation_reads == 3
    assert latest["passed_tests"] == [
        {"path": "tests/test_example.py", "test_id": "test_recovered"}
    ]


@pytest.mark.parametrize("state", ["unavailable", "deferred", "retry_deferred"])
async def test_temporary_recovery_junit_reuses_annotations_and_retries_when_eligible(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    fixture = RecoveryCheck(monkeypatch)
    fixture.lookup.side_effect = GitHubUnavailable("fixture report temporarily unavailable")
    attempted = state != "deferred"
    if attempted:
        first = await fixture.poll()
        assert first["junit_state"] == "unavailable"
        assert "passed_tests" not in first
        for remaining in reversed(range(JUNIT_UNAVAILABLE_REFRESHES)):
            cooled = await fixture.poll()
            assert cooled["junit_state"] == "unavailable"
            assert cooled["junit_unavailable_remaining"] == remaining
            assert cooled["junit_failure"] == first["junit_failure"]
            assert "passed_tests" not in cooled

    if state != "unavailable":
        for _ in range(2):
            deferred = await fixture.poll(defer=True)
            assert deferred["junit_state"] == state
            assert "passed_tests" not in deferred
    assert fixture.lookup.await_count == int(attempted)

    confirmed = [{"path": "tests/test_example.py", "test_id": "test_recovered"}]
    fixture.lookup.side_effect = None
    fixture.lookup.return_value = confirmed
    latest = await fixture.poll()
    assert fixture.annotation_reads == 1
    assert fixture.lookup.await_count == int(attempted) + 1
    assert latest["junit_evidence"] is True
    assert latest["passed_tests"] == confirmed


@pytest.mark.parametrize("partial_metadata", [False, True])
async def test_truncated_delayed_annotations_cannot_reuse_stale_success_evidence(
    blob: ArchiveServer, partial_metadata: bool
) -> None:
    fixture = JUnitFixture(blob, "annotations", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    shortened = False
    annotation_reads = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal annotation_reads
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/check-runs/102/annotations":
            annotation_reads += 1
            return httpx.Response(
                200, json=[passed_test("tests/test_same.py", "module::test_same")]
            )
        response = fixture.handle(request)
        if shortened and path == f"/commits/{FIRST}/check-runs":
            payload: dict[str, Any] = response.json()
            row: dict[str, Any] = payload["check_runs"][0]
            row["output"]["annotations_count"] = 2
            if partial_metadata:
                del row["app"], row["check_suite"], row["head_sha"]
            return httpx.Response(200, json=payload)
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        failed = await fetch_checks(api, client, "fixture", FIRST)
        fixture.step = 1
        verified = await fetch_checks(api, client, "fixture", FIRST, failed)
        assert verified.records[0].details["junit_evidence"] is True
        shortened = True
        for _ in range(2):
            verified = await fetch_checks(api, client, "fixture", FIRST, verified)
            success = verified.records[0]
            assert success.details["junit_state"] == "unavailable"
            assert "passed_tests" not in success.details
            assert "junit_evidence" not in success.details
            if partial_metadata:
                assert "app_id" not in success.details
                assert "suite_id" not in success.details
                assert success.details["junit_prior_identity"] == {
                    "app_id": 8,
                    "suite_id": RUNS[FIRST],
                }

    assert annotation_reads == 2
    assert len(blob.downloads) == 1
    success = verified.records[0]
    (failure,) = prior_check_failures(verified)
    runs = tuple(
        GitHubRecord(
            recorded.key,
            "workflow_run",
            {
                "head_sha": FIRST,
                "jobs": [{**recorded.fields, "check_run_id": recorded.fields["id"]}],
            },
            details={"workflow_id": 40},
        )
        for recorded in (success, failure)
    )
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    await record_same_head(uow, REPO, verified)
    (pair,) = main_pairs(runs, {FIRST: verified})
    await record_main_flakes(uow, REPO, pair, None)
    uow.append.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["missing_suite", "missing_app_id", "prior", "other_app", "structured"]
)
async def test_partial_actions_failure_metadata_preserves_evidence_certainty(
    blob: ArchiveServer, case: str
) -> None:
    fixture = JUnitFixture(
        blob, "annotations" if case == "structured" else "missing", single_check=True
    )
    fixture.run_status = "in_progress"
    partial = case != "prior"

    def handle(request: httpx.Request) -> httpx.Response:
        response = fixture.handle(request)
        if not partial or request.url.path != f"/repos/{REPO}/commits/{FIRST}/check-runs":
            return response
        payload: dict[str, Any] = response.json()
        row: dict[str, Any] = payload["check_runs"][0]
        if case == "missing_app_id":
            del row["app"]["id"]
        elif case == "prior":
            del row["app"], row["check_suite"], row["head_sha"]
        else:
            del row["check_suite"]
            if case == "other_app":
                row["app"]["slug"] = "some-other-app"
        return httpx.Response(200, json=payload)

    api = GitHubReadClient(blob.origin, REPO)
    previous = None
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        if case == "prior":
            previous = await fetch_checks(api, client, "fixture", FIRST)
            assert previous.records[0].details["annotations"] == []
            partial = True
        lookups = fixture.lookups.copy()
        observed = await fetch_checks(api, client, "fixture", FIRST, previous)
    details = observed.records[0].details
    if case == "other_app":
        assert details["annotations"] == []
        assert "junit_state" not in details
    elif case == "structured":
        assert details["annotations"][0]["test_id"] == "module::test_same"
        assert "junit_state" not in details
    else:
        assert details["annotations"] == []  # what GitHub's annotations said stands
        assert details["junit_state"] == "unavailable"
    assert fixture.lookups == lookups
    assert not blob.downloads


async def test_shared_junit_budget_defers_other_heads_until_next_poll(blob: ArchiveServer) -> None:
    fixture = JUnitFixture(blob, single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        budget = JUnitBudget(attempts_left=1)
        read = await fetch_checks(api, client, "fixture", FIRST, junit_budget=budget)
        deferred = await fetch_checks(api, client, "fixture", FAILED_MAIN, junit_budget=budget)
        assert read.records[0].details["junit_evidence"] is True
        assert deferred.complete
        assert deferred.records[0].details["annotations"] == []
        assert deferred.records[0].details["junit_state"] == "deferred"
        assert len(blob.downloads) == 1
        assert "suite/200" not in fixture.lookups

        budget = JUnitBudget(attempts_left=1)
        cached = await fetch_checks(api, client, "fixture", FIRST, read, junit_budget=budget)
        assert cached.records[0].details["junit_evidence"] is True
        assert budget.attempts_left == 1
        resumed = await fetch_checks(
            api, client, "fixture", FAILED_MAIN, deferred, junit_budget=budget
        )
        assert resumed.records[0].details["junit_evidence"] is True
    assert [httpx.URL(target).path for target in blob.downloads] == ["/blob/101", "/blob/104"]


async def test_detail_poll_rotates_optional_work_past_expiring_misses(
    tmp_path: Path,
    blob: ArchiveServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github")
    fixture = JUnitFixture(blob)
    extra_ids = tuple(range(110, 115))
    refreshed: list[str] = []
    attempted: list[int] = []
    seen_waiting = False

    def handle(request: httpx.Request) -> httpx.Response:
        response = fixture.handle(request)
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path.endswith("/check-runs"):
            sha = path.split("/")[2]
            refreshed.append(sha)
            if sha == FIRST:
                original: list[dict[str, Any]] = response.json()["check_runs"]
                for identifier in extra_ids:
                    check_row = check(identifier, f"job-{identifier}", "failure", sha, 0)
                    check_row["app"]["slug"] = "github-actions"
                    check_row["check_suite"]["id"] = RUNS[sha]
                    original.append(check_row)
                return httpx.Response(
                    200, json={"check_runs": original, "total_count": len(original)}
                )
        return response

    async def absent(
        _reader: JUnitReader,
        fields: dict[str, Any],
        _suite: int,
        *,
        passed: bool,
        job: object = None,
        completed_at: object = None,
    ) -> None:
        _reader.charge()  # a lookup that reads GitHub spends one of the poll's lookups
        attempted.append(fields["id"])

    monkeypatch.setattr(JUnitReader, "evidence", absent)
    monkeypatch.setattr(details_adapter, "JUnitBudget", lambda: JUnitBudget(attempts_left=1))
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    clock = FixedClock()
    ledger = Ledger(store, build_catalog(github_repository=REPO), clock, github_repository=REPO)
    credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
    puller = GitHubPoller(ledger, clock, REPO, credential, PullRequestFetcher(blob.origin, REPO), 1)
    details = GitHubDetailPoller(ledger, clock, GitHubReadClient(blob.origin, REPO), credential)
    ledger.start()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await puller.poll(client)
            for _ in range(3 * (JUNIT_MISS_REFRESHES + 1)):
                refreshed.clear()
                prior_attempts = len(attempted)
                caplog.clear()
                await details.poll(client)
                assert refreshed == [MAIN_SHA, FAILED_MAIN, FIRST]
                assert len(attempted) - prior_attempts <= 1
                # Lookups the budget left wait without a line each: one line a poll says how
                # many, and none while nothing waits.
                said = [m for m in caplog.messages if m.startswith("JUnit lookups this poll")]
                assert len(said) <= 1
                if said:
                    assert said[0].endswith(" left for a later poll")
                    seen_waiting = True
    finally:
        await ledger.stop()
        await store.close()
    assert attempted[:3] == [105, 104, 101]
    assert seen_waiting
    assert set(attempted) == {105, 104, 101, 103, *extra_ids}


async def test_budget_retries_last_check_after_its_initial_miss(
    blob: ArchiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = JUnitFixture(blob, single_check=True)
    identifiers = tuple(range(110, 110 + 2 * (JUNIT_MISS_REFRESHES + 1)))
    last = identifiers[-1]
    attempts: list[int] = []
    uploaded = False

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != f"/repos/{REPO}/commits/{FIRST}/check-runs":
            return fixture.handle(request)
        checks: list[dict[str, Any]] = []
        for identifier in identifiers:
            row = check(identifier, f"job-{identifier}", "failure", FIRST, 0)
            row["app"]["slug"] = "github-actions"
            row["check_suite"]["id"] = RUNS[FIRST]
            checks.append(row)
        return httpx.Response(200, json={"check_runs": checks, "total_count": len(checks)})

    async def evidence(
        _reader: JUnitReader,
        fields: dict[str, Any],
        _suite: int,
        *,
        passed: bool,
        job: object = None,
        completed_at: object = None,
    ) -> list[dict[str, str]] | Literal["pending"]:
        _reader.charge()  # a lookup that reads GitHub spends one of the poll's lookups
        identifier = fields["id"]
        attempts.append(identifier)
        if identifier == last and uploaded:
            return [{"path": "test.py", "test_id": "module::test_late", "excerpt": "failed"}]
        return "pending"

    monkeypatch.setattr(JUnitReader, "evidence", evidence)
    previous: GitHubResource | None = None
    api = GitHubReadClient(blob.origin, REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        for _ in range(3 * len(identifiers)):
            previous = await fetch_checks(
                api, client, "fixture", FIRST, previous, junit_budget=JUnitBudget(attempts_left=1)
            )
            latest = previous.records[-1].details
            if latest.get("junit_evidence") is True:
                assert latest["annotations"][0]["test_id"] == "module::test_late"
                break
            if latest.get("junit_miss_remaining") == JUNIT_MISS_REFRESHES:
                assert latest["annotations"] == []
                uploaded = True
        else:
            pytest.fail("The delayed report never received a retry slot")
    assert attempts[: len(identifiers)] == list(identifiers)
    assert attempts.count(last) == 2


TESTCASE = '<testcase classname="module" name="test" file="tests/test.py"/>'


@pytest.mark.parametrize(
    "archive",
    [
        b"x",
        zipped("<testsuite>"),
        zipped(f"<testsuite tests='2'>{TESTCASE}</testsuite>"),
        zipped(f"<testsuite>{TESTCASE}{TESTCASE}</testsuite>"),
        zipped(f"<testsuite>{TESTCASE.replace('tests/', '../')}</testsuite>"),
        zipped(f"<testsuite>{TESTCASE.replace('tests/', 'C:/')}</testsuite>"),
        zipped(
            f"<testsuite>{TESTCASE.replace('tests/', '')}</testsuite>", members=("../junit.xml",)
        ),
        zipped(f"<testsuite>{TESTCASE}</testsuite>", members=("junit.xml", "other.xml")),
        zipped(f"<testsuite>{TESTCASE.replace('/>', " status='notrun'/>")}</testsuite>"),
        zipped('<!DOCTYPE testsuite [<!ENTITY x "data">]><testsuite>&x;</testsuite>'),
        zipped('<!DOCTYPE testsuite SYSTEM "file:///unreadable"><testsuite/>'.encode("utf-16")),
        zipped("<testsuite>" + " " * MAX_XML + "</testsuite>"),
        zipped("<testsuite>" * 40 + "</testsuite>" * 40),
    ],
)
def test_invalid_junit_never_becomes_an_empty_report(archive: bytes) -> None:
    with pytest.raises(ValueError, match=r"JUnit|UTF-8|utf-8"):
        junit_evidence(archive, passed=True)


@pytest.mark.parametrize(
    ("passed", "count", "error"),
    [
        (False, 0, "does not confirm"),
        (False, 1, None),
        (False, 300, None),
        (False, 301, "too many failed testcases"),
        (True, 1, None),
        (True, 5000, None),
        (True, 5001, "too many testcases"),
    ],
)
def test_bounds_junit_failure_and_success_evidence(
    passed: bool, count: int, error: str | None
) -> None:
    mark = ("<failure/>", "<error/>") if not passed else ("", "")
    cases = "".join(
        f'<testcase classname="module" name="test_{index}" file="test.py">'
        f"{mark[index % 2]}</testcase>"
        for index in range(count)
    )
    archive = zipped(f'<testsuite tests="{count}">{cases}</testsuite>')
    if error is not None:
        with pytest.raises(ValueError, match=error):
            junit_evidence(archive, passed=passed)
    else:
        assert len(junit_evidence(archive, passed=passed)) == count


@pytest.mark.parametrize(
    "url",
    [
        "https://results-receiver.actions.githubusercontent.com.evil.invalid/blob",
        "https://results-receiver.actions.githubusercontent.com:444/blob",
        "https://results-receiver.actions.githubusercontent.com@outside.invalid/blob",
        "https://user@results-receiver.actions.githubusercontent.com/blob",
        "http://test.blob.core.windows.net/blob",
        "https://outside.invalid/test.blob.core.windows.net",
        "http://127.0.0.1:9001/blob",
        "//test.blob.core.windows.net/blob",
    ],
)
def test_only_allowed_download_origins(url: str) -> None:
    with pytest.raises(ValueError, match="JUnit download"):
        _download_url(url, "http://127.0.0.1:9000")


@pytest.mark.parametrize(
    "url",
    [
        "https://results-receiver.actions.githubusercontent.com/blob?sig=fixture",
        "https://test.blob.core.windows.net/blob?sig=fixture",
        "http://127.0.0.1:9000/blob?sig=fixture",
    ],
)
def test_accepts_supported_download_origins(url: str) -> None:
    assert str(_download_url(url, "http://127.0.0.1:9000")) == url


async def test_a_failed_lookup_is_logged_once_while_its_cause_stands(
    blob: ArchiveServer, caplog: pytest.LogCaptureFixture
) -> None:
    fixture = JUnitFixture(blob, "wrong_digest", single_check=True)
    api = GitHubReadClient(blob.origin, REPO)
    observed: GitHubResource | None = None
    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        for _ in range(2 * (JUNIT_UNAVAILABLE_REFRESHES + 1)):
            observed = await fetch_checks(api, client, "fixture", FIRST, observed)
    said = [r.getMessage() for r in caplog.records if r.name == "plotroom.adapters.github.ci"]
    [message] = said
    assert "check 101" in message
    assert "JUnitEvidenceError, JUnit artifact digest did not match" in message
    assert "/blob/" not in message
