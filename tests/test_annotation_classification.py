"""What counts as a test among a check's failure annotations, for red main and for flakes (#332).

The GitHub adapter keeps the title of every failure annotation as ``test_id``. A linter's title
(``ruff (F401)``) is stored the same way as a test's, so one classifier, ``classify_annotation``,
decides which annotations are tests, and both readers use it:

- ``main_red`` lists tests only for annotations that are tests, lists the rest as notes, and shows
  the failing step's log excerpt unless every annotation is a test.
- The flake rules open the candidates they always opened and record how sure the identity is.

Shapes here are real where a real one could be had:

- ``RUFF`` is ruff 0.17.6's own ``--output-format=github`` line, as the check-runs annotations
  API returns it (title ``ruff (F401)``, the message the matcher's text).
- ``MERGE_GATE`` and ``EXIT_STATUS`` are the two annotations of this repository's own failed
  "Merge gate" job 143624605865 (``gh api repos/mgd43b/plotroom/check-runs/143624605865/annotations``).
- ``VITEST`` is what vitest 2.1.8's GitHub Actions reporter prints (read from its source): the
  title is the full name ``file > suite > test`` and ``file`` is the nearest stack frame, which
  is a source file when the assertion fails inside it. The pytest and jest GitHub reporters emit
  no title at all, so they never reach this classifier as tests.
- The log is the real ruff failure log of ``tests/test_actions_log_failure.py``.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import create_autospec

import pytest

from plotroom.adapters.github.ci import _annotations  # pyright: ignore[reportPrivateUsage]
from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.main_red import excerpt, job_report
from plotroom.core.merge_flakes import (
    NOT_A_TEST,
    TEST,
    UNCONFIRMED,
    classify_annotation,
    has_test_identity,
    record_same_head,
)
from plotroom.core.unit_of_work import UnitOfWork

FIXTURES = Path(__file__).parent / "fixtures" / "actions_logs"
RUFF_LOG = (FIXTURES / "ruff_check_failure.log").read_text(encoding="utf-8")
PYTEST_LOG = (FIXTURES / "pytest_import_errors.log").read_text(encoding="utf-8")

# Rows as the check-runs annotations API returns them, trimmed to what the adapter reads.
RUFF_ROW = {
    "path": "src/plotroom/core/main_red.py",
    "annotation_level": "failure",
    "title": "ruff (F401)",
    "message": "src/plotroom/core/main_red.py:1:8: F401 `os` imported but unused\n"
    "  help: Remove unused import: `os`",
}
MERGE_GATE_ROW = {
    "path": ".github",
    "annotation_level": "failure",
    "title": "Merge gate",
    "message": "could not read the pull request: the pull request's head is f43311a91164",
}
EXIT_STATUS_ROW = {
    "path": ".github",
    "annotation_level": "failure",
    "title": "",
    "message": "Process completed with exit code 1.",
}
VITEST_ROW = {
    "path": "src/format.ts",
    "annotation_level": "failure",
    "title": "tests/format.test.ts > format > pads a number",
    "message": "AssertionError: expected '7' to be '07'",
}


def entry(row: dict[str, Any]) -> dict[str, str]:
    """The stored form of a failure annotation (what the adapter keeps)."""
    return {"path": row["path"], "test_id": row["title"], "excerpt": row["message"]}


class Pages:
    """Stands in for the read client: yields the annotation rows of one check run."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def pages(self, *_: Any, **__: Any) -> Any:
        for row in self.rows:
            yield row


async def stored(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    return await _annotations(Pages(rows), None, "t", 1, len(rows), passed=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path", "title", "confirmed", "kind"),
    [
        ("src/format.ts", VITEST_ROW["title"], False, TEST),  # vitest: full name on a source file
        ("tests/test_x.py", "tests.test_x::test_y", False, TEST),  # JUnit's classname::name
        ("tests/test_x.py", "tests/test_x.py::test_y[a b]", False, TEST),  # a pytest node id
        ("tests/format.test.ts", "format \u203a pads a number", False, TEST),  # a jest full name
        ("src/x.py", "ruff (F401)", False, UNCONFIRMED),  # a rule on a source file
        ("tests/test_x.py", "test_y", False, UNCONFIRMED),  # bare, nothing confirms it
        ("tests/test_x.py", "test_y", True, TEST),  # bare, a test source names it
        ("src/x.py", "ruff (F401)", True, TEST),  # confirmation outranks the title's shape
        (".github", "Merge gate", False, NOT_A_TEST),  # the workflow's own annotation
        (".github/workflows/ci.yml", "tests::x", False, NOT_A_TEST),
        ("src/x.py", "", False, NOT_A_TEST),  # no title, so no identity
        ("", "tests::x", False, NOT_A_TEST),
        ("tests/../x.py", "tests::x", False, NOT_A_TEST),
    ],
)
def test_one_classifier_says_which_annotations_are_tests(
    path: str, title: str, confirmed: bool, kind: str
) -> None:
    assert classify_annotation(path, title, confirmed=confirmed) == kind


@pytest.mark.parametrize("row", [RUFF_ROW, MERGE_GATE_ROW, EXIT_STATUS_ROW, VITEST_ROW])
async def test_the_adapter_still_stores_every_title_so_the_classifier_decides(
    row: dict[str, Any],
) -> None:
    (kept,) = await stored([row])
    assert kept["path"] == row["path"]
    assert kept["test_id"] == row["title"]
    assert has_test_identity(kept["path"], kept["test_id"]) == bool(
        row["title"] and row["path"] != ""
    )


JOB = {"id": 7, "name": "lint", "conclusion": "failure", "check_run_id": 70}


def checks_with(*rows: dict[str, Any]) -> GitHubResource:
    check = GitHubRecord(
        "70",
        "check_run",
        {"id": 70, "name": "lint", "status": "completed", "conclusion": "failure"},
        details={"annotations": [entry(row) for row in rows]},
    )
    return GitHubResource((check,))


def log_of(text: str) -> dict[str, Any]:
    return {"job": 7, "text": text, "truncated": False, "bytes": len(text)}


def test_a_titled_lint_annotation_on_a_source_file_does_not_hide_the_log() -> None:
    report = job_report(JOB, checks_with(RUFF_ROW, EXIT_STATUS_ROW), log_of(RUFF_LOG))
    assert "tests" not in report
    assert report["log_excerpt"].splitlines()[0] == "Found 2 errors."
    assert report["failing_step"] == "Run uv run ruff check src tests"
    assert report["annotations"] == [
        {
            "path": RUFF_ROW["path"],
            "title": "ruff (F401)",
            "excerpt": excerpt(RUFF_ROW["message"]),
        }
    ]


def test_a_note_without_a_log_still_names_the_rule() -> None:
    report = job_report(JOB, checks_with(RUFF_ROW), None)
    assert "tests" not in report
    assert report["annotations"][0]["title"] == "ruff (F401)"


def test_a_test_shaped_annotation_on_a_source_file_is_a_failing_test() -> None:
    report = job_report(JOB, checks_with(VITEST_ROW, EXIT_STATUS_ROW), log_of(PYTEST_LOG))
    assert report["tests"] == [
        {
            "path": "src/format.ts",
            "test": "tests/format.test.ts > format > pads a number",
            "excerpt": "AssertionError: expected '7' to be '07'",
        }
    ]
    assert "log_excerpt" not in report  # every annotation is a test
    assert "annotations" not in report


def test_a_test_and_a_lint_annotation_together_keep_the_log_and_both_readings() -> None:
    report = job_report(JOB, checks_with(VITEST_ROW, RUFF_ROW), log_of(RUFF_LOG))
    assert [test["test"] for test in report["tests"]] == [VITEST_ROW["title"]]
    assert [note["title"] for note in report["annotations"]] == ["ruff (F401)"]
    assert report["log_excerpt"].splitlines()[0] == "Found 2 errors."


def test_a_bare_title_is_a_test_when_the_log_names_that_failing_test() -> None:
    title = "test_clean_witnesses_only_pass_in_synthetic_mode[True]"
    bare = {**VITEST_ROW, "path": "tests/test_epic_two_acceptance.py", "title": title}
    report = job_report(JOB, checks_with(bare), log_of(PYTEST_LOG))
    assert [test["test"] for test in report["tests"]] == [title]


def test_a_bare_title_is_not_confirmed_by_the_same_name_in_another_file() -> None:
    title = "test_clean_witnesses_only_pass_in_synthetic_mode[True]"
    elsewhere = {**VITEST_ROW, "path": "src/other.py", "title": title}
    report = job_report(JOB, checks_with(elsewhere), log_of(PYTEST_LOG))
    assert "tests" not in report
    assert report["annotations"][0]["title"] == title
    assert report["log_excerpt"].startswith("E ")


def test_a_bare_name_in_the_log_with_no_file_confirms_nothing() -> None:
    # go test's "--- FAIL: TestFormat" names no file, so it cannot say where an annotation is.
    go_log = (
        "2026-12-01T10:00:00.0000000Z ##[group]Run go test ./...\n"
        "2026-12-01T10:00:01.0000000Z --- FAIL: TestFormat (0.00s)\n"
        "2026-12-01T10:00:01.0000000Z FAIL\n"
        "2026-12-01T10:00:02.0000000Z ##[error]Process completed with exit code 1.\n"
        "2026-12-01T10:00:03.0000000Z Post job cleanup.\n"
    )
    unrelated = {**RUFF_ROW, "title": "TestFormat"}
    report = job_report(JOB, checks_with(unrelated), log_of(go_log))
    assert "tests" not in report
    assert report["failing_tests"] == ["TestFormat"]
    assert report["log_excerpt"]


def test_a_non_test_annotation_without_a_message_still_keeps_the_log_in_view() -> None:
    silent = {**RUFF_ROW, "message": ""}
    report = job_report(JOB, checks_with(VITEST_ROW, silent), log_of(RUFF_LOG))
    assert [test["test"] for test in report["tests"]] == [VITEST_ROW["title"]]
    # The title is still a diagnostic, and the log is not hidden.
    assert report["annotations"] == [
        {"path": RUFF_ROW["path"], "title": "ruff (F401)", "excerpt": ""}
    ]
    assert report["log_excerpt"].splitlines()[0] == "Found 2 errors."


def test_a_bare_title_the_log_does_not_name_is_only_a_note() -> None:
    bare = {**VITEST_ROW, "path": "tests/test_x.py", "title": "test_y"}
    report = job_report(JOB, checks_with(bare), log_of(PYTEST_LOG))
    assert "tests" not in report
    assert report["annotations"][0]["title"] == "test_y"
    assert report["log_excerpt"].startswith("E ")


def test_the_workflows_own_annotations_stay_notes_and_never_tests() -> None:
    report = job_report(JOB, checks_with(MERGE_GATE_ROW, EXIT_STATUS_ROW), log_of(PYTEST_LOG))
    assert "tests" not in report
    assert report["log_excerpt"]
    assert [note["path"] for note in report["annotations"]] == [".github"]


# The flake rules open the candidates they always opened; they record how sure the identity is.


def same_head_pair(rows: list[dict[str, Any]], passed: list[str]) -> GitHubResource:
    failure = GitHubRecord(
        "101",
        "check_run",
        {"id": 101, "name": "lint", "status": "completed", "conclusion": "failure"}
        | {"head_sha": "1" * 40},
        details={
            "app_id": 8,
            "suite_id": 7,
            "completed_at": 1,
            "annotations": [entry(row) for row in rows],
        },
    )
    success = GitHubRecord(
        "102",
        "check_run",
        {"id": 102, "name": "lint", "status": "completed", "conclusion": "success"}
        | {"head_sha": "1" * 40},
        details={
            "app_id": 8,
            "suite_id": 7,
            "completed_at": 2,
            "passed_tests": [
                {"path": row["path"], "test_id": title} for row in rows for title in passed
            ],
        },
    )
    return GitHubResource(
        (success,),
        attributes={
            "prior_failures": {failure.key: {"fields": failure.fields, "details": failure.details}}
        },
    )


async def candidates(rows: list[dict[str, Any]], passed: list[str] | None = None) -> list[Any]:
    uow = create_autospec(UnitOfWork, instance=True)
    uow.find_event.return_value = None
    uow.append.return_value = SimpleNamespace(created=False)
    await record_same_head(uow, "o/r", same_head_pair(rows, passed or []))
    return [call.args[0] for call in uow.append.await_args_list]


@pytest.mark.parametrize(
    ("row", "passed", "recorded"),
    [
        (VITEST_ROW, [], TEST),
        ({**VITEST_ROW, "title": "test_y"}, [], UNCONFIRMED),  # bare, fail then pass: still opens
        ({**VITEST_ROW, "title": "test_y"}, ["test_y"], TEST),  # a pass notice confirms it
        (RUFF_ROW, [], UNCONFIRMED),
    ],
)
async def test_a_same_head_fail_then_pass_opens_a_candidate_and_records_the_identity(
    row: dict[str, Any], passed: list[str], recorded: str
) -> None:
    (event,) = await candidates([row], passed)
    assert event.fields["path"] == row["path"]
    assert event.fields["test_id"] == row["title"]
    assert event.fields["test_identity"] == recorded


async def test_a_gate_jobs_stated_reason_is_no_candidate_even_after_a_pass_on_its_head() -> None:
    assert await candidates([MERGE_GATE_ROW]) == []
    assert not job_report(JOB, checks_with(MERGE_GATE_ROW), None).get("tests")


@pytest.mark.parametrize("row", [VITEST_ROW, RUFF_ROW, {**VITEST_ROW, "title": "t"}])
async def test_both_readers_classify_an_annotation_the_same_way(row: dict[str, Any]) -> None:
    # No log and no pass notice on either side, so the only evidence is the annotation itself.
    (event,) = await candidates([row])
    report = job_report(JOB, checks_with(row), None)
    listed_as_test = bool(report.get("tests"))
    assert listed_as_test == (event.fields["test_identity"] == TEST)
