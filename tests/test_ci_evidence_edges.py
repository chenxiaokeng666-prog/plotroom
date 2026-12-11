"""CI evidence at its edges: costly characters in a log page, post steps, Node and pytest ids.

Each test states the behavior that should hold. The regression tests fail on main `9a98895` and the
controls pass on it; the regressions are:

- ``ci_log`` pages a log of emoji or escaped control characters instead of returning an empty
  page whose continuation points back at itself.
- The log keeper holds on to a post-action step's own failure, as ``locate_failure`` reads it,
  when a verbose post step pushes that failure out of the tail.
- A bare annotation title is confirmed by a node:test spec log that names the same file and test.
- node:test's spec reporter gives a failing test's id when its file path holds a space.
- A pytest parameter id holding `` - `` is kept whole in the failing test ids.
"""

import gzip
from pathlib import Path
from typing import Any

import pytest

from plotroom.core.github_projection import GitHubRecord, GitHubResource
from plotroom.core.job_failure import locate_failure, log_lines
from plotroom.core.log_keeper import LogKeeper
from plotroom.core.main_red import MAX_LOG_CHARS, job_report
from plotroom.core.snapshot import render_job_log

FIXTURES = Path(__file__).parent / "fixtures" / "actions_logs"
SEPARATOR = "\u203a"  # node:test and Playwright put this between a file and a test name


def read(name: str) -> str:
    path = FIXTURES / name
    if not path.exists():
        return gzip.decompress((FIXTURES / f"{name}.gz").read_bytes()).decode("utf-8")
    return path.read_text(encoding="utf-8")


NODE_SPEC = read("node_test_spec_failure.log")
NODE_SPEC_ID = f"math.test.js:11:3 {SEPARATOR} multiplies two numbers"


# --- CI log pagination gets stuck on an emoji or escaped control character -----------------


def kept_log(text: str) -> dict[str, Any]:
    return {"job": 9, "run": 3, "truncated": False, "bytes": len(text.encode()), "text": text}


@pytest.mark.parametrize("char", ["a", "\u20ac", "\U0001f600", "\x02"])
def test_every_log_page_makes_progress_whatever_the_characters(char: str) -> None:
    # A one-line log of 1,000 copies of one character, paged with a small budget. Every page must
    # hold a segment and continue past where it began, or the reader asks for it again forever.
    log = kept_log(char * 1000)
    page = render_job_log(log, 0, 256)
    assert page["lines"], f"empty page for {char!r}: {page}"
    assert page.get("next_offset", page["total_lines"]) > page["offset"], page


@pytest.mark.parametrize(
    "text", ["\U0001f600" * 1000, "\x02" * 1000, "\U0001f600" * 1000 + "\x02" * 1000]
)
def test_paging_a_log_reads_back_all_of_its_text(text: str) -> None:
    log = kept_log(text)
    offset = 0
    read_back: list[str] = []
    # Bounded: one page per segment at most, so a page that does not advance fails, not hangs.
    for _ in range(len(text) + 1):
        page = render_job_log(log, offset, 256)
        read_back.extend(page["lines"])
        if "next_offset" not in page:
            break
        assert page["next_offset"] > offset, f"page at {offset} continues at {offset}"
        offset = page["next_offset"]
    assert "".join(read_back) == text


@pytest.mark.parametrize(("char", "next_offset"), [("a", 3), ("\u20ac", 1)])
def test_an_ordinary_log_pages_as_before(char: str, next_offset: int) -> None:
    page = render_job_log(kept_log(char * 1000), 0, 256)
    assert (page["offset"], page["next_offset"]) == (0, next_offset)


# --- Trimming a long CI log can discard the actual failure in a post-action step ------------


def stamp(i: int, text: str) -> str:
    return f"2026-12-03T14:{i // 60000:02d}:{i // 1000 % 60:02d}.{i % 1000:03d}0000Z {text}"


def post_step_failure_log(progress_lines: int) -> str:
    # The job's own steps pass; a post step fails, then prints a long run of routine progress.
    body = [
        "##[group]Run uv run pytest",
        "##[endgroup]",
        *(f"tests/test_x.py::test_{n} PASSED" for n in range(50)),
        "Post job cleanup.",
        "##[group]Post Run finalizer",
        "##[endgroup]",
        "fatal finalizer error: could not flush the release manifest",
        *(f"finalizer: uploaded chunk {n} of the release manifest" for n in range(progress_lines)),
        "##[error]Process completed with exit code 1.",
    ]
    return "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"


def keep(text: str) -> str:
    """What ``fetch_job_log`` keeps of a log: the keeper's result less its cut-through line."""
    body = text.encode()
    keeper = LogKeeper(MAX_LOG_CHARS)
    keeper.feed(body)
    kept = keeper.result()
    out = kept.decode("utf-8", errors="replace")
    if len(body) > len(kept) and "\n" in out:
        out = out.split("\n", 1)[1]
    return out


def test_a_short_post_step_failure_log_is_kept_with_its_failure() -> None:
    # Control: a log that fits is kept whole, and its post step's failure is found.
    text = post_step_failure_log(20)
    assert keep(text) == text
    failure = locate_failure(text)
    assert failure is not None
    assert failure.step == "Post Run finalizer"
    assert log_lines(text)[failure.line].startswith("fatal finalizer error")


def test_a_post_step_failure_further_back_than_the_tail_is_still_kept() -> None:
    text = post_step_failure_log(5000)
    assert len(text.encode()) > MAX_LOG_CHARS + 64 * 1024
    # The full log names the post step and its error.
    whole = locate_failure(text)
    assert whole is not None
    assert whole.step == "Post Run finalizer"
    assert log_lines(text)[whole.line].startswith("fatal finalizer error")
    # So must what is kept of it.
    kept = keep(text)
    assert len(kept.encode()) <= MAX_LOG_CHARS + 1
    failure = locate_failure(kept)
    assert failure is not None, "the kept log shows no failure at all"
    assert failure.step == "Post Run finalizer", f"kept log names step {failure.step!r}"
    assert log_lines(kept)[failure.line].startswith("fatal finalizer error"), log_lines(kept)[
        failure.line
    ]


def test_a_failing_job_step_still_wins_over_a_failing_post_step() -> None:
    body = [
        "##[group]Run uv run pytest",
        "##[endgroup]",
        "FAILED tests/test_x.py::test_first - AssertionError: boom",
        *(f"tests/test_x.py::test_{n} PASSED" for n in range(6000)),
        "##[error]Process completed with exit code 1.",
        "Post job cleanup.",
        "##[group]Post Run finalizer",
        "##[endgroup]",
        "fatal finalizer error: could not flush the release manifest",
        "##[error]Process completed with exit code 1.",
    ]
    text = "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"
    assert len(text.encode()) > MAX_LOG_CHARS
    whole = locate_failure(text)
    assert whole is not None
    assert whole.step == "Run uv run pytest"
    failure = locate_failure(keep(text))
    assert failure is not None
    assert failure.step == "Run uv run pytest"


def test_a_post_step_with_no_header_of_its_own_is_kept_as_the_full_log_reads_it() -> None:
    # Actions often prints a post step's output straight after the cleanup line, with no group.
    body = [
        "##[group]Run uv run pytest",
        "##[endgroup]",
        *(f"tests/test_x.py::test_{n} PASSED" for n in range(50)),
        "Post job cleanup.",
        "fatal finalizer error: could not flush the release manifest",
        *(f"finalizer: uploaded chunk {n} of the release manifest" for n in range(5000)),
        "##[error]Process completed with exit code 1.",
    ]
    text = "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"
    assert len(text.encode()) > MAX_LOG_CHARS
    whole = locate_failure(text)
    kept = locate_failure(keep(text))
    assert whole is not None
    assert kept is not None
    assert kept.step == whole.step


# --- A Node test failure annotation loses its structured test identity ----------------------

JOB = {"id": 7, "name": "test", "conclusion": "failure", "check_run_id": 70}


def checks_with(*annotations: dict[str, str]) -> GitHubResource:
    check = GitHubRecord(
        "70",
        "check_run",
        {"id": 70, "name": "test", "status": "completed", "conclusion": "failure"},
        details={"annotations": list(annotations)},
    )
    return GitHubResource((check,))


def test_a_bare_node_test_title_is_a_test_when_the_spec_log_names_that_failing_test() -> None:
    # The log names the failing test in node:test's own form: file:line:col, then the name.
    failure = locate_failure(NODE_SPEC)
    assert failure is not None
    assert NODE_SPEC_ID in failure.tests
    annotation = {
        "path": "math.test.js",
        "test_id": "multiplies two numbers",
        "excerpt": "AssertionError: Expected values to be strictly equal",
    }
    log = {"job": 7, "text": NODE_SPEC, "truncated": False, "bytes": len(NODE_SPEC)}
    report = job_report(JOB, checks_with(annotation), log)
    assert report.get("annotations") is None, f"read as an annotation: {report.get('annotations')}"
    assert [test["test"] for test in report.get("tests", [])] == ["multiplies two numbers"]


@pytest.mark.parametrize(
    ("logged_path", "title", "is_test"),
    [
        ("/home/runner/work/app/app/math.test.js", "multiplies two numbers", True),
        ("D:\\a\\app\\app\\math.test.js", "multiplies two numbers", True),  # a Windows runner
        ("sub/math.test.js", "multiplies two numbers", False),  # the same name in another file
        ("math.test.js", "adds two numbers", False),  # another title
    ],
)
def test_a_logged_node_test_confirms_only_its_own_file_and_title(
    logged_path: str, title: str, is_test: bool
) -> None:
    text = NODE_SPEC.replace("math.test.js:", f"{logged_path}:")
    annotation = {"path": "math.test.js", "test_id": title, "excerpt": "AssertionError: no"}
    log = {"job": 7, "text": text, "truncated": False, "bytes": len(text)}
    report = job_report(JOB, checks_with(annotation), log)
    assert bool(report.get("tests")) is is_test, report


# --- Node spec logs lose failing test IDs when the file path contains spaces ----------------


def test_a_node_spec_failure_in_a_file_without_spaces_names_its_test() -> None:
    # Control: the fixture as Node printed it.
    failure = locate_failure(NODE_SPEC)
    assert failure is not None
    assert failure.tests == (NODE_SPEC_ID,)


def test_a_node_spec_failure_in_a_path_with_spaces_names_its_test() -> None:
    text = NODE_SPEC.replace("test at math.test.js:", "test at tests/unit math/math test.js:")
    assert text != NODE_SPEC
    failure = locate_failure(text)
    assert failure is not None
    assert failure.tests == (
        f"tests/unit math/math test.js:11:3 {SEPARATOR} multiplies two numbers",
    )


# --- A pytest parameter containing a spaced hyphen is truncated in CI evidence --------------


@pytest.mark.parametrize(
    "summary",
    [
        "FAILED tests/test_case.py::test_case[input - output] - AssertionError: assert 1 == 2",
        "FAILED tests/test_case.py::test_case[input - output]",
    ],
    ids=["with-message", "without-message"],
)
def test_a_pytest_parameter_id_holding_a_spaced_hyphen_is_kept_whole(summary: str) -> None:
    text = "\n".join(
        stamp(i, line)
        for i, line in enumerate(
            [
                "##[group]Run uv run pytest",
                "##[endgroup]",
                "=========================== short test summary info ============================",
                summary,
                "========================= 1 failed, 3 passed in 0.12s ==========================",
                "##[error]Process completed with exit code 1.",
            ]
        )
    )
    failure = locate_failure(text)
    assert failure is not None
    assert failure.tests == ("tests/test_case.py::test_case[input - output]",)
