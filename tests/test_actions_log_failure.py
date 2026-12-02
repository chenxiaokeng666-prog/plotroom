"""Red-main excerpts and ci_log offsets against real GitHub Actions job logs.

The first fix for these was written from GitHub's documentation and missed on a live repository,
so these tests read logs GitHub (and the tools themselves) really produced.

- ``pytest_import_errors.log`` is a trimmed copy of the raw log of job 142847381969
  ("check (python 3.15)", run 46704598881) of this repository's own public CI, fetched as the
  poller fetches it: ``gh api --allow-escape-sequences repos/mgd43b/plotroom/actions/jobs/
  142847381969/logs``. Its lines carry timestamps, the first line a byte order mark, and some
  ANSI escapes. The only ``##[error]`` line in the original is the generic ``Process completed
  with exit code 1.``; the failure is 85 pytest setup errors above it. Trimming dropped repetitive
  passing-test and error-block lines and nothing else.
- ``pytest_verbose_failure.log``, ``ruff_check_failure.log`` and ``ruff_format_failure.log`` are
  the real output of pytest -v --color=yes and of ruff, wrapped in the step markers, timestamps
  and cleanup tail Actions writes around a step. The pytest run has passing tests whose ids
  contain the words error, failure and fatal.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github import job_logs as job_logs_module
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError
from plotroom.core.github_projection import CHECKS, MAIN_CI, GitHubRecord, GitHubResource
from plotroom.core.job_failure import is_exit_status, locate_failure, log_lines
from plotroom.core.ledger import Ledger
from plotroom.core.main_red import MAIN_RED, MAX_LOG_CHARS, job_report, log_excerpt
from plotroom.core.merge_gate import GatePolicy
from plotroom.core.snapshot import render_job_log
from plotroom.core.unit_of_work import UnitOfWork

FIXTURES = Path(__file__).parent / "fixtures" / "actions_logs"
REAL = (FIXTURES / "pytest_import_errors.log").read_text(encoding="utf-8")
PYTEST_VERBOSE = (FIXTURES / "pytest_verbose_failure.log").read_text(encoding="utf-8")
RUFF_CHECK = (FIXTURES / "ruff_check_failure.log").read_text(encoding="utf-8")
RUFF_FORMAT = (FIXTURES / "ruff_format_failure.log").read_text(encoding="utf-8")

ERROR_LINE = "E   ImportError: cannot import name 'MERGER_BACKFILL_WINDOW'"
# What GitHub attaches to every failed step, as its check-run annotations API returns it.
EXIT_STATUS_ANNOTATION = {
    "path": ".github",
    "test_id": "",
    "excerpt": "Process completed with exit code 1.",
}
NOT_THE_FAILURE = ("Process completed", "Post job cleanup", "git version", "Cleaning up")

REPO = "fixture/repo"
NOW = "2026-12-01T18:00:00.000000Z"
HEAD = "a" * 40


def test_the_real_log_has_the_marks_that_missed_the_first_fix() -> None:
    assert REAL.startswith("﻿2026-12-01T")
    assert "\x1b[" in REAL
    errors = [line for line in log_lines(REAL) if line.startswith("##[error]")]
    assert errors == ["##[error]Process completed with exit code 1."]
    assert log_lines(REAL)[0] == "Current runner version: '2.338.2'"  # no byte order mark


def test_the_excerpt_of_the_real_log_is_the_pytest_failure_not_the_cleanup() -> None:
    failure = locate_failure(REAL)
    assert failure is not None
    assert failure.step == "Run uv run pytest"
    assert log_lines(REAL)[failure.line].startswith(ERROR_LINE)
    assert failure.tests[0] == (
        "tests/test_epic_two_acceptance.py::test_clean_witnesses_only_pass_in_synthetic_mode[True]"
    )
    excerpt = log_excerpt(REAL)
    assert excerpt.splitlines()[0].startswith(ERROR_LINE)
    assert len(excerpt.splitlines()) == 2  # the error and where it was raised, not the next block
    assert not any(text in excerpt for text in NOT_THE_FAILURE)


def test_a_real_log_cut_at_its_head_still_gives_the_pytest_failure() -> None:
    # The poller keeps the last MAX_LOG_CHARS of a log; here the cut falls after the first error.
    lines = REAL.splitlines()
    first_error = next(i for i, line in enumerate(lines) if ERROR_LINE in line)
    cut = "\n".join(lines[first_error + 2 :])
    assert len(cut) < MAX_LOG_CHARS
    failure = locate_failure(cut)
    assert failure is not None
    assert failure.step is None
    assert any(text.startswith("ERROR tests/") for text in log_lines(cut))
    excerpt = log_excerpt(cut)
    assert excerpt.splitlines()[0].startswith("E ")
    assert not any(text in excerpt for text in NOT_THE_FAILURE)
    assert failure.tests


def test_ci_log_opens_the_real_log_at_the_failure() -> None:
    log: dict[str, Any] = {
        "job": 142847381969,
        "run": "46704598881/1",
        "truncated": False,
        "bytes": len(REAL),
        "text": REAL,
    }
    for budget in (2000, 600):
        start = render_job_log(log, 0, budget)
        page = render_job_log(log, 0, budget, at="failure")
        assert page["offset"] == start["failure_offset"]
        assert ERROR_LINE in page["lines"][0]
        assert page["lines"][0].startswith("2026-12-01T17:41:56")  # a raw line, as ci_log pages
        step = render_job_log(log, 0, budget, at="step")
        assert "##[group]Run uv run pytest" in step["lines"][0]
        # The failure offset counts as ci_log pages: reading on from offset 0 reaches the same line.
        pages = [start]
        while "next_offset" in pages[-1]:
            pages.append(render_job_log(log, pages[-1]["next_offset"], budget))
        everything = [line for one in pages for line in one["lines"]]
        assert ERROR_LINE in everything[start["failure_offset"]]
        assert "Run uv run pytest" in everything[start["step_offset"]]


def test_a_job_report_ignores_the_exit_status_annotation_and_reads_the_log() -> None:
    job = {"id": 7, "name": "check", "conclusion": "failure", "check_run_id": 70}
    check = GitHubRecord(
        "70",
        "check_run",
        {"id": 70, "name": "check", "status": "completed", "conclusion": "failure"},
        details={"annotations": [EXIT_STATUS_ANNOTATION]},
    )
    log = {"job": 7, "text": REAL, "truncated": False, "bytes": len(REAL)}
    report = job_report(job, GitHubResource((check,)), log)
    assert "tests" not in report
    assert report["failing_step"] == "Run uv run pytest"
    assert report["log_excerpt"].splitlines()[0].startswith(ERROR_LINE)
    assert len(report["failing_tests"]) > 1
    assert report["failing_tests"][0].endswith(
        "test_clean_witnesses_only_pass_in_synthetic_mode[True]"
    )


def test_a_job_report_keeps_annotations_that_name_a_test_or_a_reason() -> None:
    job = {"id": 7, "name": "check", "conclusion": "failure", "check_run_id": 70}
    annotations = [
        EXIT_STATUS_ANNOTATION,
        {"path": "src/x.py", "test_id": "", "excerpt": "F401 `os` imported but unused"},
        {"path": "tests/test_x.py", "test_id": "test_x::test_y", "excerpt": "assert 1 == 2"},
        {"path": ".github", "test_id": "Build failed", "excerpt": "::error title=Build failed"},
    ]
    check = GitHubRecord(
        "70",
        "check_run",
        {"id": 70, "name": "check", "status": "completed", "conclusion": "failure"},
        details={"annotations": annotations},
    )
    report = job_report(job, GitHubResource((check,)), None)
    assert report["tests"] == [
        {"path": "tests/test_x.py", "test": "test_x::test_y", "excerpt": "assert 1 == 2"}
    ]
    assert report["annotations"] == [
        {"path": "src/x.py", "excerpt": "F401 `os` imported but unused"},
        {"path": ".github", "title": "Build failed", "excerpt": "::error title=Build failed"},
    ]
    assert is_exit_status("Process completed with exit code 143.")
    assert not is_exit_status("Process completed with exit code 1. See above")


def test_passing_tests_whose_ids_say_error_are_not_the_failure() -> None:
    failure = locate_failure(PYTEST_VERBOSE)
    assert failure is not None
    assert failure.step == "Run uv run pytest -v --color=yes"
    lines = log_lines(PYTEST_VERBOSE)
    assert lines[failure.line].startswith("E       AssertionError: assert [1, 2, 3] == [1, 2, 4]")
    assert failure.tests == ("tests/errors/test_error_paths.py::test_reports_error_when_broken",)
    excerpt = log_excerpt(PYTEST_VERBOSE)
    assert excerpt.splitlines()[0].startswith("E       AssertionError")
    assert "PASSED" not in excerpt
    log = {"job": 1, "run": "1/1", "truncated": False, "bytes": 1, "text": PYTEST_VERBOSE}
    page = render_job_log(log, 0, 2000, at="failure")
    assert "AssertionError" in page["lines"][0]
    assert "PASSED" not in "\n".join(render_job_log(log, 0, 2000)["lines"][: page["offset"]][-1])


def test_a_lint_step_that_fails_with_its_own_output_shows_that_output() -> None:
    failure = locate_failure(RUFF_CHECK)
    assert failure is not None
    assert failure.step == "Run uv run ruff check src tests"
    excerpt = log_excerpt(RUFF_CHECK)
    assert excerpt.splitlines()[0] == "Found 2 errors."
    assert "Process completed" not in excerpt


def test_a_step_whose_output_names_no_error_shows_its_last_lines_not_the_exit_status() -> None:
    failure = locate_failure(RUFF_FORMAT)
    assert failure is not None
    assert failure.step == "Run uv run ruff format --check src tests"
    lines = log_lines(RUFF_FORMAT)
    assert lines[failure.line] == "|"
    assert log_excerpt(RUFF_FORMAT).splitlines()[:2] == ["|", "1 file would be reformatted"]


# The whole path: the poller keeps the real log, and the item the orchestrator reads names the
# failure although GitHub's own annotation for the job says only "Process completed".


def check_with_annotation() -> GitHubRecord:
    return GitHubRecord(
        "70",
        "check_run",
        {
            "id": 70,
            "name": "check (python 3.15)",
            "status": "completed",
            "conclusion": "failure",
            "head_sha": HEAD,
        },
        details={"annotations": [EXIT_STATUS_ANNOTATION]},
    )


async def test_a_real_red_main_item_names_the_failure_and_ci_log_opens_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        FixedClock(datetime.fromisoformat(NOW)),
        github_repository=REPO,
        merge_gate_policy=GatePolicy(ci_workflow="ci.yml"),
    )
    ledger.start()
    await ledger.set_github_error(None)
    job = {
        "id": 142847381969,
        "name": "check (python 3.15)",
        "status": "completed",
        "conclusion": "failure",
        "check_run_id": 70,
    }
    run = GitHubRecord(
        "46704598881/1",
        "workflow_run",
        {
            "id": 46704598881,
            "status": "completed",
            "conclusion": "failure",
            "head_sha": HEAD,
            "attempt": 1,
            "jobs": [job],
        },
        details={"jobs_complete": True, "workflow_id": 5, "created_at": NOW},
    )

    async def seed(uow: UnitOfWork) -> None:
        attributes = {"branch": "main", "head_sha": HEAD, "workflow": "ci.yml"}
        await uow.save_github_resource(
            REPO, MAIN_CI, "", GitHubResource((run,), attributes=attributes, as_of=NOW)
        )
        await uow.save_github_resource(
            REPO, CHECKS, HEAD, GitHubResource((check_with_annotation(),))
        )

    async def tail(url: httpx.URL, keep: int, limit: int) -> tuple[bytes, int]:
        body = REAL.encode()
        return body[-keep:], len(body)

    async def nothing(_self: GitHubDetailPoller, _client: httpx.AsyncClient, _token: str) -> None:
        return None

    monkeypatch.setattr(job_logs_module, "download_tail", tail)
    monkeypatch.setattr(GitHubDetailPoller, "_poll_resources", nothing)
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            302, headers={"Location": "https://results-receiver.actions.githubusercontent.com/x"}
        )
    )
    try:
        await ledger.run("system", seed)
        poller = GitHubDetailPoller(
            ledger,
            FixedClock(datetime.fromisoformat(NOW)),
            GitHubReadClient("https://api.github.com", REPO),
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
            ci_workflow="ci.yml",
        )
        async with httpx.AsyncClient(transport=transport) as client:
            await poller.poll(client)
        _, rows = await ledger.read_next("orchestrator", 0, 50)
        [item] = [row for row in rows if row.kind == MAIN_RED]
        [reported] = item.context["jobs"]
        assert "tests" not in reported
        assert reported["failing_step"] == "Run uv run pytest"
        assert reported["log_excerpt"].startswith(ERROR_LINE)
        assert reported["failing_tests"][0].startswith("tests/test_epic_two_acceptance.py::")
        kept = await ledger.read_job_log("orchestrator", 142847381969)
        page = render_job_log(kept, 0, 2000, at="failure")
        assert ERROR_LINE in page["lines"][0]
        with pytest.raises(LedgerError):
            await ledger.read_job_log("worker:w", 142847381969)
        assert json.dumps(item.context)  # the item stays plain data
    finally:
        await ledger.stop()
        await store.close()


def test_an_error_line_that_mentions_passed_tests_is_still_an_error_line() -> None:
    log = actions_step(["building", "Error: expected 3 tests passed, got 2", "cleaning up"])
    failure = locate_failure(log)
    assert failure is not None
    assert log_lines(log)[failure.line] == "Error: expected 3 tests passed, got 2"


def actions_step(output: list[str]) -> str:
    lines = ["##[group]Run ./check.sh", "##[endgroup]", *output]
    lines.append("##[error]Process completed with exit code 1.")
    return "\n".join(f"2026-12-01T17:41:56.0000000Z {line}" for line in lines)


def test_a_failed_test_line_ending_in_a_percentage_is_not_a_passing_line() -> None:
    # pytest -v --tb=no -rN: no traceback section and no short summary to anchor on.
    log = actions_step(
        [
            "tests/test_x.py::test_a PASSED                                         [ 50%]",
            "tests/test_x.py::test_b FAILED                                         [100%]",
            "=========================== 1 failed, 1 passed in 0.05s ============================",
        ]
    )
    failure = locate_failure(log)
    assert failure is not None
    assert log_lines(log)[failure.line].startswith("tests/test_x.py::test_b FAILED")


def test_a_diagnostic_ending_in_a_percentage_is_still_an_error_line() -> None:
    log = actions_step(["uploading", "Error: upload failed [50%]", "cleaning up"])
    failure = locate_failure(log)
    assert failure is not None
    assert log_lines(log)[failure.line] == "Error: upload failed [50%]"
    xdist = actions_step(
        ["[gw0] [ 25%] PASSED tests/errors/test_x.py::test_a[error-case]", "Error: boom"]
    )
    failure = locate_failure(xdist)
    assert failure is not None
    assert log_lines(xdist)[failure.line] == "Error: boom"
