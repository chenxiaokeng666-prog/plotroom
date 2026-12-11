"""Find where a failing Actions job went wrong in its raw log.

A raw job log is one line per output line, each prefixed with a timestamp. A step opens with a
``##[group]Run ...`` line, GitHub marks the failure with ``##[error]``, and then Actions appends
its post-job cleanup, which says nothing about why the job failed. Both the red-main excerpts and
``ci_log`` use this one reading of the log, so they agree on where the failure is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

STEP_WIDTH = 120
MAX_TEST_IDS = 20
EXCERPT_CONTEXT = 2  # lines of a step's output kept when it names no error
TAP_BLOCK_LINES = 40  # how far a TAP "not ok" line's YAML block is read

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TIMESTAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) ?")
_STEPS = ("##[group]Run ", "##[group]Post Run ")
_GROUP_END = "##[endgroup]"
_ERROR = "##[error]"
_CLEANUP = "Post job cleanup."
_ERROR_LINE = re.compile(
    r"(?i)(\b(error|errors|fail|failed|failure|fatal|exception|traceback|panic|assertionerror)\b"
    r"|^E {2,}\S)"
)
_NO_ERROR = re.compile(
    r"(?i)\b0 (errors?|failed|failures?)\b|\bno (errors?|failures?)\b|\b(?:fail|failures?) 0\s*$"
)
# A line that reports a test passing says nothing of a failure, whatever its test id spells:
# pytest -v ("tests/errors/test_x.py::test_y[error-case] PASSED  [ 25%]", or xdist's
# "[gw0] [ 25%] PASSED tests/..."), its progress lines ("tests/test_x.py ....  [ 25%]"), go
# test ("--- PASS: TestError"), node:test's spec and TAP reporters (a check mark and the name,
# "ok 3 - name", an info line such as its "fail 0" count) and Playwright's list and line reporters
# (a check mark, a test number and "[chromium] > file > name"; "[1/5]" and the same name). A failed
# test's line, or a diagnostic ending in a percentage, is not one.
_PASSING = re.compile(
    r"^\S+::.*\b(?:PASSED|SKIPPED|XFAIL|XPASS)\b(?:\s+\(.*\))?(?:\s+\[\s*\d+%\])?\s*$"
    r"|^(?:\[gw\d+\]\s+)?(?:\[\s*\d+%\]\s+)?(?:PASSED|SKIPPED|XFAIL|XPASS)\s+\S+::"
    r"|^\S+\.py\s+[.sxX]+\s+\[\s*\d+%\]\s*$"
    r"|^--- (?:PASS|SKIP)\b|^=== RUN\b"
    r"|^(?:[\u2714\u2713\ufe63\u25b6]|ok \d+(?: - |$)|# Subtest:)"
    r"|^\u2139 (?:tests|suites|pass|skipped|todo|duration_ms)\b"
    r"|^not ok \d+ - .*# (?:SKIP|TODO)\b"
    r"|^- +\d+ (?:\[[^\]]+\] \u203a )?\S+:\d+:\d+ \u203a "
    r"|^\[\d+/\d+\] (?:\[[^\]]+\] \u203a )?\S+:\d+:\d+ \u203a "
)
# What a test runner prints about a failure, read by structure as pytest's sections are. node:test's
# spec reporter ends with a "failing tests:" section (marked with a heavy X, U+2716) that gives each
# failed test its error; its TAP reporter prints "not ok N - name" with a YAML block that holds the
# error. Playwright's list, line and dot reporters end with numbered blocks, "1) [project] >
# file:line:col > title" (the separator is U+203A, then a rule of U+2500), each with the error, and
# the list reporter marks a failed spec with U+2718 as it runs.
_NODE_DETAILS = re.compile(r"^\u2716 failing tests:$")
_NODE_FAILED = re.compile(r"^\u2716 (\S.*?)(?: \(\d[\d.]*m?s\))?$")
# The location is unquoted, so a path may hold spaces: it ends at its line and column.
_NODE_AT = re.compile(r"^test at (.+:\d+:\d+)$")
_TAP_FAILED = re.compile(r"^not ok \d+ - (?!.*# (?:SKIP|TODO)\b)(.+?)(?: # .*)?$")
# "not ok 2 - x # TODO" and "# SKIP" are not failures, and neither is the YAML block that follows
_TAP_DIRECTED = re.compile(r"^(?:not )?ok \d+ - .*# (?:SKIP|TODO)\b")
_TAP_ERROR = re.compile(r"^error: ")
_TAP_END = re.compile(r"^(?:ok|not ok) \d+\b|^# Subtest:|^\.\.\.$")
_TAP_TYPE = re.compile(r"^type: '(\w+)'")
_PLAYWRIGHT_BLOCK = re.compile(
    r"^\d+\) ((?:\[[^\]]+\] \u203a )?\S+:\d+:\d+ \u203a .+?)(?: \u2500+)?$"
)
# A failed test as a runner marks it while it runs: node:test's "✖ name (1.2ms)" and the list
# reporter's "✘  4 [project] > file:line:col > title". Another tool's "✖ 1 problem (1 error)"
# summary is not one.
_PLAYWRIGHT_MARK = re.compile(
    r"^\u2718\s+\d+\s+((?:\[[^\]]+\] \u203a )?\S+:\d+:\d+ \u203a .+?)(?: \(\d[\d.]*m?s\))?$"
)
_RUNNER_FAILED = re.compile(
    r"^(?:\u2716 .+ \(\d[\d.]*m?s\)$"
    r"|\u2718\s+\d+\s+(?:\[[^\]]+\] \u203a )?\S+:\d+:\d+ \u203a )"
)
_EXIT_STATUS = re.compile(r"^(?:##\[error\])?Process completed with exit code -?\d+\.?$")
_PYTEST_SECTION = re.compile(r"^=+ (FAILURES|ERRORS) =+$")
_PYTEST_SUMMARY = re.compile(r"^=+ short test summary info =+$")
_PYTEST_E_LINE = re.compile(r"^E {2,}\S")
_PYTEST_BLOCK = re.compile(r"^(_+ .+ _+|={3,} .*)$")
_TEST_ID = (
    # pytest's short summary: a node id ends at " - message", except inside a bracketed
    # parameter id, which may itself hold spaces and " - " and runs to its closing bracket.
    re.compile(r"^(?:FAILED|ERROR) (\S+::[^\s\[]*(?:\[.*?\](?= - |\s*$))?)(?: - .*)?\s*$"),
    re.compile(r"^--- FAIL: (\S+)"),  # go test
)


@dataclass(frozen=True)
class Failure:
    """Where a job's log shows it failed, as indexes into the log's lines."""

    line: int  # the first error line
    end: int  # the first line of Actions' post-job cleanup, or the log's length
    step: str | None = None  # the failing step as the log names it, "Run ..."
    step_line: int | None = None  # the line that opens that step
    tests: tuple[str, ...] = ()  # failing test ids the step's output lists
    at: datetime | None = None  # when the step's failure was logged


def _clean(line: str) -> tuple[str, datetime | None]:
    line = _ANSI.sub("", line.lstrip("\ufeff"))  # the first line of a log carries a byte order mark
    match = _TIMESTAMP.match(line)
    if match is None:
        return line.strip(), None
    try:
        stamp = datetime.fromisoformat(match.group(1))
    except ValueError:
        stamp = None
    return line[match.end() :].strip(), stamp


def log_lines(text: str) -> list[str]:
    """The log's lines without their timestamps."""
    return [_clean(line)[0] for line in text.splitlines()]


def is_exit_status(message: str) -> bool:
    """Whether a message is only the runner's report of a step's exit status, not a reason."""
    return bool(_EXIT_STATUS.match(message.strip()))


def _is_passing(text: str) -> bool:
    return bool(_PASSING.search(text))


def line_text(line: str) -> str:
    """One raw log line as the readers here see it: no timestamp, color or byte order mark."""
    return _clean(line)[0]


def is_step_start(text: str) -> bool:
    return text.startswith(_STEPS)


def is_error_mark(text: str) -> bool:
    return text.startswith(_ERROR)


def is_cleanup(text: str) -> bool:
    return text == _CLEANUP


def is_group_end(text: str) -> bool:
    return text == _GROUP_END


def is_runner_marker(text: str) -> bool:
    """Whether a line is a test runner's own mark of a failed test (see ``_runner_failure``)."""
    return bool(
        _RUNNER_FAILED.match(text) or _TAP_FAILED.match(text) or _PLAYWRIGHT_BLOCK.match(text)
    )


def tap_excused(state: int, text: str) -> tuple[int, bool]:
    """Walk a log's TAP results: whether a line belongs to a SKIP or TODO result and its YAML block.

    ``state`` is 0 outside such a result, 1 right after its line (a YAML block may follow) and 2
    inside the block. Returns the new state and whether this line is excused.
    """
    if state == 2:
        if text == "...":
            return 0, True
        if not _TAP_END.match(text):
            return 2, True
    elif state == 1 and text == "---":
        return 2, True
    if _TAP_DIRECTED.match(text):
        return 1, True
    return 0, False


def is_failure_line(text: str) -> bool:
    """Whether a line of a step's output could be where the step first shows it failed.

    The log keeper uses this to hold on to the log around a failure it cannot keep whole, so it
    must hold for every line ``locate_failure`` could pick as the first error line of a step.
    """
    if is_runner_marker(text):
        return True
    return (
        bool(_ERROR_LINE.search(text))
        and not _NO_ERROR.search(text)
        and not _is_passing(text)
        and not _EXIT_STATUS.match(text)
    )


def _runner_failure(texts: list[str], first: int, stop: int) -> int | None:
    """The line where a test runner's own report says why a test failed, or None.

    node:test's spec reporter gives the test's name, then its error, in a closing "failing tests"
    section; its TAP reporter gives the error in the YAML block of a "not ok" line. Playwright
    gives each failed test a numbered block that starts with its title and then its error; a
    reporter that only marks failures as they happen (the list reporter's "✘") gives that line.
    """
    for i in range(first, stop + 1):
        if _NODE_DETAILS.match(texts[i]):
            return next((j for j in range(i + 1, stop + 1) if _NODE_FAILED.match(texts[j])), i)
    block = next((i for i in range(first, stop + 1) if _PLAYWRIGHT_BLOCK.match(texts[i])), None)
    if block is not None:
        # A log cut at its head starts its blocks part way (at "37)"); the "✘" lines that came
        # before name the first failure then.
        inline = next((i for i in range(first, block) if _RUNNER_FAILED.match(texts[i])), None)
        return block if inline is None or texts[block].startswith("1)") else inline
    for i in range(first, stop + 1):
        if _TAP_FAILED.match(texts[i]):
            for j in range(i + 1, min(i + TAP_BLOCK_LINES, stop + 1)):
                if _TAP_ERROR.match(texts[j]):
                    return j
                if _TAP_END.match(texts[j]):
                    break
            return i
    return next((i for i in range(first, stop + 1) if _RUNNER_FAILED.match(texts[i])), None)


def _runner_tests(texts: list[str], first: int, stop: int, limit: int) -> list[str]:
    """Up to ``limit`` failed tests a runner's report names: file and title, as it prints them."""
    found: list[str] = []
    for i in range(first, stop + 1):
        if len(found) >= limit:
            break
        text = texts[i]
        if _NODE_DETAILS.match(text):
            where = ""
            for j in range(i + 1, stop + 1):
                if (at := _NODE_AT.match(texts[j])) is not None:
                    where = at.group(1)
                elif (named := _NODE_FAILED.match(texts[j])) is not None and where:
                    found.append(f"{where} \u203a {named.group(1)}")
                    where = ""
        elif (block := _PLAYWRIGHT_BLOCK.match(text)) is not None:
            found.append(block.group(1))
        elif (marked := _PLAYWRIGHT_MARK.match(text)) is not None:
            found.append(marked.group(1))  # a log cut before its blocks still has these
        elif (tap := _TAP_FAILED.match(text)) is not None:
            for j in range(i + 1, min(i + TAP_BLOCK_LINES, stop + 1)):
                if (kind := _TAP_TYPE.match(texts[j])) is not None:
                    if kind.group(1) != "suite":  # a suite fails because a test in it did
                        found.append(tap.group(1))
                    break
                if _TAP_END.match(texts[j]):
                    break
    unique = list(dict.fromkeys(found))
    return unique[:limit]


def _first_failure_line(texts: list[str], first: int, stop: int, marker: int | None) -> int | None:
    """The line where the failing step's own output shows what went wrong.

    A pytest run is read by its structure: the first ``E`` line of its FAILURES or ERRORS section,
    else the first failed test its summary lists. That text also survives a log cut at its head.
    A node:test or Playwright run is read the same way, by what its reporter prints about a failure.
    Any other step gives its first error-looking line that does not report something passing. A
    step with no such line gives the end of its own output, never the generic ``##[error]``
    annotation GitHub adds after it.
    """
    stop = min(stop, len(texts) - 1)
    summary = next((i for i in range(first, stop + 1) if _PYTEST_SUMMARY.match(texts[i])), None)
    section = next((i for i in range(first, stop + 1) if _PYTEST_SECTION.match(texts[i])), None)
    if section is not None or summary is not None:
        begin = section if section is not None else first
        until = summary if summary is not None and summary > begin else stop + 1
        for i in range(begin, until):
            if _PYTEST_E_LINE.match(texts[i]):
                return i
        if summary is not None:
            for i in range(summary + 1, stop + 1):
                if any(pattern.match(texts[i]) for pattern in _TEST_ID):
                    return i
    if (reported := _runner_failure(texts, first, stop)) is not None:
        return reported
    tap = 0
    for i in range(first, stop + 1):
        tap, excused = tap_excused(tap, texts[i])
        if not excused and is_failure_line(texts[i]):
            return i
    if marker is None:
        return None
    # The step's last lines before the mark: all it said about why it failed.
    if not _EXIT_STATUS.match(texts[marker]):
        return marker  # an error mark that says more than the exit status is the best line
    output = [i for i in range(first, marker) if texts[i] and not texts[i].startswith("##[")]
    return output[-EXCERPT_CONTEXT] if len(output) >= EXCERPT_CONTEXT else (output or [marker])[0]


def block_end(lines: list[str], failure: Failure) -> int:
    """Where the failure's own text ends: at the runner's exit status, which is not a reason.

    A pytest report also stops at the next report's header, and a test marked on its own line
    (a failed spec in a runner's list) stops at the next test's line.
    """
    pytest = bool(_PYTEST_E_LINE.match(lines[failure.line]))
    marked = bool(_RUNNER_FAILED.match(lines[failure.line]))
    return next(
        (
            i
            for i in range(failure.line + 1, failure.end)
            if _EXIT_STATUS.match(lines[i])
            or (pytest and _PYTEST_BLOCK.match(lines[i]))
            or (marked and (_is_passing(lines[i]) or _RUNNER_FAILED.match(lines[i])))
        ),
        failure.end,
    )


def locate_failure(text: str) -> Failure | None:
    """The failing step and its first error line, or None when the log shows neither."""
    cleaned = [_clean(line) for line in text.splitlines()]
    texts = [line for line, _ in cleaned]
    end = next((i for i, line in enumerate(texts) if line == _CLEANUP), len(texts))
    # The job fails at the last step that errors before the cleanup; an earlier ``##[error]`` can
    # be an annotation or a step allowed to fail.
    marker = next(
        (i for i in range(end - 1, -1, -1) if texts[i].startswith(_ERROR)),
        None,
    )
    if marker is None:
        # The job passed up to its cleanup, so an error after it is a post step's own failure.
        marker = next(
            (i for i in range(len(texts) - 1, end - 1, -1) if texts[i].startswith(_ERROR)), None
        )
        if marker is not None:
            end = len(texts)
    stop = marker if marker is not None else end - 1
    step_line = next(
        (i for i in range(min(stop, end - 1), -1, -1) if texts[i].startswith(_STEPS)), None
    )
    first = 0
    if step_line is not None:
        first = step_line + 1
        # The step's own header (its script and environment) is not its output.
        for i in range(step_line + 1, stop + 1):
            if texts[i] == _GROUP_END:
                first = i + 1
                break
            if texts[i].startswith("##["):
                break
    line = _first_failure_line(texts, first, stop, marker)
    if line is None:
        return None
    step = None
    if step_line is not None:
        step = texts[step_line].removeprefix("##[group]")[:STEP_WIDTH]
    tests: list[str] = []
    for i in range(first, stop + 1):
        if len(tests) >= MAX_TEST_IDS:
            break
        for pattern in _TEST_ID:
            if (found := pattern.match(texts[i])) and found.group(1) not in tests:
                tests.append(found.group(1))
    if len(tests) < MAX_TEST_IDS:
        named = _runner_tests(texts, first, stop, MAX_TEST_IDS - len(tests))
        tests.extend(name for name in named if name not in tests)
    # Only the failure mark's own time ranks jobs; a stray error-looking line proves nothing.
    at = cleaned[marker][1] if marker is not None else None
    return Failure(line, end, step, step_line, tuple(tests[:MAX_TEST_IDS]), at)
