"""Red-main excerpts and ci_log offsets for node:test and Playwright, and a log kept around its failure.

A live check of 0.2.4 on a real red main found two reporters read wrongly: the excerpt and
``failure_offset`` of a node:test job landed on passing "✔" lines whose test names hold words like
"error", and a Playwright job's excerpt was the "Usage:" text that follows its failures. A job log
longer than ``MAX_LOG_CHARS`` was also kept from its tail only, so a failure in the middle was lost.

The fixtures in ``fixtures/actions_logs`` are real tool output, run in a scratch folder with a
passing test whose name holds "error" or "fails" beside the failing ones, and wrapped the way
Actions writes a job log (a timestamp on every line, a byte order mark first, ``##[group]Run``
steps, ``##[error]Process completed with exit code 1.``, then the post-job cleanup). The tool's
own absolute paths are replaced with ``/home/runner/work/demo/demo``.

- ``node_test_spec_failure.log`` and ``node_test_tap_failure.log``: ``node --test`` v26 with its
  spec (colored) and TAP reporters, 25 passing tests and a suite of 5 with one failing test.
- ``playwright_{list,line,dot}_failure.log``: ``@playwright/test`` 1.65 run in Chromium against a
  suite where two of five tests fail (a locator timeout and a text mismatch); the list log is
  colored. Its failed tests print "Usage:" lines after their traces.
- ``playwright_long_failure.log.gz``: the list reporter on 260 passing tests and 86 failing ones
  with long diffs, 513 KB. Its first failed spec is on line 13, long before the last 256 KB.
"""

# ruff: noqa: RUF001  (the runners print these characters, and the tests spell them)

import gzip
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from plotroom.adapters.github import job_logs as job_logs_module
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.core.job_failure import Failure, locate_failure, log_lines
from plotroom.core.log_keeper import LogKeeper
from plotroom.core.main_red import MAX_LOG_CHARS, log_excerpt
from plotroom.core.snapshot import render_job_log

ANSI = re.compile(r"\x1b\[[0-9;]*m")
FIXTURES = Path(__file__).parent / "fixtures" / "actions_logs"
API = "https://api.github.com"
REPO = "fixture/repo"


def read(name: str) -> str:
    path = FIXTURES / name
    if not path.exists():
        return gzip.decompress((FIXTURES / f"{name}.gz").read_bytes()).decode("utf-8")
    return path.read_text(encoding="utf-8")


NODE_SPEC = read("node_test_spec_failure.log")
NODE_TAP = read("node_test_tap_failure.log")
PLAYWRIGHT = {
    reporter: read(f"playwright_{reporter}_failure.log") for reporter in ("list", "line", "dot")
}
LONG = read("playwright_long_failure.log")

PASSING_LINE = ("✔", "✓", "ok ", "[1/", "[2/", "[3/", "ℹ", "▶", "# Subtest")
FIRST_FAILURE = "1) [chromium] › tests/shop.spec.js:16:3 › shop › opens the order history"


def failing(text: str) -> tuple[list[str], Failure]:
    lines = log_lines(text)
    failure = locate_failure(text)
    assert failure is not None
    return lines, failure


@pytest.mark.parametrize(
    "text",
    [NODE_SPEC, NODE_TAP, *PLAYWRIGHT.values(), LONG],
    ids=["spec", "tap", "list", "line", "dot", "long"],
)
def test_the_first_error_line_is_never_a_passing_test(text: str) -> None:
    lines, failure = failing(text)
    assert not lines[failure.line].startswith(PASSING_LINE)
    assert not log_excerpt(text).startswith(PASSING_LINE)
    assert "Usage:" not in log_excerpt(text)
    assert not any(word in log_excerpt(text) for word in ("Post job cleanup", "Process completed"))


def test_the_real_logs_have_the_marks_the_readers_must_handle() -> None:
    for text in (NODE_SPEC, NODE_TAP, *PLAYWRIGHT.values(), LONG):
        assert text.startswith("﻿2026-12-03T")
        assert log_lines(text)[-6] == "##[error]Process completed with exit code 1."
    assert "\x1b[" in NODE_SPEC
    assert "\x1b[" in PLAYWRIGHT["list"]
    # Passing tests whose names hold the words an error reader looks for.
    assert "✔ reports an error for division by zero" in "\n".join(log_lines(NODE_SPEC))
    assert "✓  1 [chromium] › tests/shop.spec.js:4:3 › shop › shows an error banner" in (
        "\n".join(log_lines(PLAYWRIGHT["list"]))
    )


def test_a_node_spec_failure_is_found_in_its_details_not_in_passing_tests() -> None:
    lines, failure = failing(NODE_SPEC)
    assert failure.step == "Run node --test --test-reporter=spec ."
    assert lines[failure.line].startswith("✖ multiplies two numbers")
    # The failing-tests section: the test's name, then why it failed.
    assert lines[failure.line - 1].startswith("test at math.test.js:11:3")
    assert failure.tests == ("math.test.js:11:3 › multiplies two numbers",)
    excerpt = log_excerpt(NODE_SPEC).splitlines()
    assert excerpt[0].startswith("✖ multiplies two numbers")
    assert excerpt[1].startswith("AssertionError [ERR_ASSERTION]: Expected values to be strictly")
    assert excerpt[2] == "6 !== 7"
    assert failure.line > max(i for i, line in enumerate(lines) if line.startswith("✔"))


def test_a_node_tap_failure_is_found_by_its_not_ok_block() -> None:
    lines, failure = failing(NODE_TAP)
    assert failure.step == "Run node --test --test-reporter=tap ."
    assert lines[failure.line].startswith("error: ")
    assert "6 !== 7" in lines[failure.line + 1 : failure.line + 5]
    # Only the test is listed: the suite fails because a test in it did.
    assert failure.tests == ("multiplies two numbers",)
    assert log_excerpt(NODE_TAP).splitlines()[-1] == "6 !== 7"


@pytest.mark.parametrize("reporter", ["list", "line", "dot"])
def test_a_playwright_failure_is_found_in_its_numbered_block(reporter: str) -> None:
    text = PLAYWRIGHT[reporter]
    lines, failure = failing(text)
    assert failure.step == f"Run npx playwright test --reporter={reporter}"
    assert lines[failure.line].startswith(FIRST_FAILURE)
    assert failure.tests == (
        "[chromium] › tests/shop.spec.js:16:3 › shop › opens the order history",
        "[chromium] › tests/shop.spec.js:20:3 › shop › shows the total",
    )
    excerpt = log_excerpt(text).splitlines()
    assert excerpt[0].startswith(FIRST_FAILURE)
    assert excerpt[1] == "TimeoutError: locator.waitFor: Timeout 500ms exceeded."


def test_a_playwright_log_cut_before_its_blocks_names_the_first_failed_spec() -> None:
    # The list reporter marks a failed spec as it runs; its blocks come last. A log cut part way
    # through them starts at a later block, and the spec marked first is the first failure.
    lines = PLAYWRIGHT["list"].splitlines()
    first_block = next(i for i, line in enumerate(lines) if FIRST_FAILURE in line)
    second_block = next(i for i, line in enumerate(lines) if " 2) [chromium]" in line)
    cut = "\n".join(lines[:first_block] + lines[second_block:])
    found_lines, failure = failing(cut)
    assert found_lines[failure.line].startswith("✘  4 [chromium] › tests/shop.spec.js:16:3")
    assert log_excerpt(cut) == found_lines[failure.line]


def test_ci_log_opens_a_runner_log_at_the_failure_and_the_step() -> None:
    for text, first in (
        (NODE_SPEC, "✖ multiplies two numbers"),
        (PLAYWRIGHT["list"], FIRST_FAILURE),
    ):
        log: dict[str, Any] = {"job": 1, "truncated": False, "bytes": len(text), "text": text}
        for budget in (2000, 600):
            start = render_job_log(log, 0, budget)
            page = render_job_log(log, 0, budget, at="failure")
            assert page["offset"] == start["failure_offset"]
            assert ANSI.sub("", page["lines"][0].split("Z ", 1)[1]).strip().startswith(first)
            step = render_job_log(log, 0, budget, at="step")
            assert "##[group]Run" in step["lines"][0]


def test_passing_runner_lines_are_not_failures_in_any_step() -> None:
    # The same words in a plain step's passing lines of another runner: nothing to find but the
    # step's own last lines.
    passing = [
        "✔ reports an error (0.2ms)",
        "ok 4 - handles a fatal failure",
        "✓  3 [chromium] › a.spec.ts:1:1 › fails over",
        "[3/9] [chromium] › a.spec.ts:1:1 › fails over",
        "ℹ fail 0",
        "# fail 0",
    ]
    lines = [
        "2026-12-03T14:00:00.0000000Z ##[group]Run run-tests",
        "2026-12-03T14:00:00.0000001Z ##[endgroup]",
        *(f"2026-12-03T14:00:01.000000{i}Z {text}" for i, text in enumerate(passing)),
        "2026-12-03T14:00:02.0000000Z cleaning up the scratch folder",
        "2026-12-03T14:00:02.0000001Z ##[error]Process completed with exit code 1.",
        "2026-12-03T14:00:03.0000000Z Post job cleanup.",
    ]
    log = "\n".join(lines)
    found_lines, failure = failing(log)
    assert not found_lines[failure.line].startswith(PASSING_LINE)
    assert failure.tests == ()


# --- a long log is kept around its first failure ---------------------------------------------


class Body(httpx.AsyncByteStream):
    def __init__(self, body: bytes, chunk: int) -> None:
        self.body = body
        self.chunk = chunk

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), self.chunk):
            yield self.body[start : start + self.chunk]


def serve(monkeypatch: pytest.MonkeyPatch, body: bytes, chunk: int = 16384) -> list[httpx.URL]:
    """Answer the log download (made with a transport of its own) with ``body``."""
    requests: list[httpx.URL] = []

    async def handle(_self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request.url)
        return httpx.Response(200, stream=Body(body, chunk))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return requests


async def fetch(job: int = 9) -> dict[str, Any]:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            302,
            headers={"Location": "https://results-receiver.actions.githubusercontent.com/logs/9"},
        )
    )
    async with httpx.AsyncClient(transport=transport) as client:
        return await job_logs_module.fetch_job_log(
            GitHubReadClient(API, REPO), client, "TOKEN", job
        )


async def test_a_failure_before_the_tail_is_kept_with_one_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = LONG.encode()
    assert len(body) > 2 * MAX_LOG_CHARS
    requests = serve(monkeypatch, body)
    log = await fetch()
    assert len(requests) == 1
    assert log["truncated"] is True
    assert log["bytes"] == len(body)
    assert len(log["text"]) <= MAX_LOG_CHARS
    lines, failure = failing(log["text"])
    assert failure.step == "Run npx playwright test --reporter=list"
    assert failure.step_line is not None
    assert lines[failure.step_line] == "##[group]Run npx playwright test --reporter=list"
    # The first failed spec, with its error, not the passing tests around it or a later spec's.
    assert lines[failure.line].startswith(
        "1) [chromium] › tests/bulk.spec.js:13:7 › bulk › receipt 3"
    )
    assert log_excerpt(log["text"]).splitlines()[1].startswith("Error: expect(locator)")
    # The end of the log is still there for the failure details and the cleanup.
    assert lines[-6] == "##[error]Process completed with exit code 1."
    assert any(line.startswith("260 passed") or line.startswith("86 failed") for line in lines)


async def test_the_kept_log_says_which_lines_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    body = LONG.encode()
    serve(monkeypatch, body)
    log = await fetch()
    full = LONG.splitlines()
    kept = log["text"].splitlines()
    marks = [i for i, line in enumerate(kept) if "##[plotroom]lines " in line]
    assert len(marks) == 3  # before the step, between its opening line and the window, the tail
    for mark in marks:
        first, last = kept[mark].split("lines ")[1].split(" of ")[0].split("-")
        # What comes right before and after the gap are the full log's lines on either side of it.
        assert mark == 0 or kept[mark - 1] == full[int(first) - 2]
        assert kept[mark + 1] == full[int(last)]
    # Everything outside the gaps is the full log, line for line.
    held = [line for line in kept if "##[plotroom]lines " not in line]
    assert held[0] == full[full.index(held[0])]
    assert held[-1] == full[-1]


async def test_ci_log_pages_the_windowed_log_at_the_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, LONG.encode())
    log = await fetch()
    budget = 4000
    start = render_job_log(log, 0, budget)
    assert start["truncated"] is True
    assert start["bytes"] == len(LONG.encode())
    page = render_job_log(log, 0, budget, at="failure")
    assert page["offset"] == start["failure_offset"]
    assert "receipt 3 fails when the totals differ" in page["lines"][0]
    step = render_job_log(log, 0, budget, at="step")
    assert step["lines"][0].split("Z ", 1)[1] == "##[group]Run npx playwright test --reporter=list"
    # Reading on from offset 0 reaches the same lines at the offsets the first page reports.
    pages = [start]
    while "next_offset" in pages[-1]:
        pages.append(render_job_log(log, pages[-1]["next_offset"], budget))
    everything = [line for one in pages for line in one["lines"]]
    assert "receipt 3 fails when the totals differ" in everything[start["failure_offset"]]
    assert "Run npx playwright test" in everything[start["step_offset"]]
    assert sum("##[plotroom]lines " in line for line in everything) == 3


async def test_a_failure_inside_the_tail_is_kept_as_it_always_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A long log whose failing step starts in the last MAX_LOG_CHARS: the tail is all there is.
    lines = LONG.splitlines()
    endgroup = [i for i, line in enumerate(lines) if line.endswith("##[endgroup]")][1]
    block = next(i for i, line in enumerate(lines) if "  1) [chromium]" in line)
    step = lines[: endgroup + 1] + lines[block : block + 600] + lines[-6:]
    padding = ("x" * 99 + "\n").encode() * (MAX_LOG_CHARS // 100)
    body = padding + ("\n".join(step) + "\n").encode()
    assert len(body) > MAX_LOG_CHARS + 10_000
    serve(monkeypatch, body)
    log = await fetch()
    assert log["truncated"] is True
    assert "##[plotroom]" not in log["text"]
    assert log["text"] == body[-MAX_LOG_CHARS:].decode().split("\n", 1)[1]
    failure = locate_failure(log["text"])
    assert failure is not None
    assert failure.step is not None


@pytest.mark.parametrize("chunk", [1, 37, 4096, 1 << 20])
def test_what_is_kept_does_not_depend_on_how_the_log_arrives(chunk: int) -> None:
    # Byte by byte is checked on the small log, with a budget that makes it cut.
    body = LONG.encode() if chunk > 1 else NODE_TAP.encode()
    keep = MAX_LOG_CHARS if chunk > 1 else 4000
    keeper = LogKeeper(keep, window=1500)
    for start in range(0, len(body), chunk):
        keeper.feed(body[start : start + chunk])
    kept = keeper.result()
    whole = LogKeeper(keep, window=1500)
    whole.feed(body)
    assert kept == whole.result()
    assert keeper.total == len(body)
    assert kept.startswith(b"\n")
    assert len(kept) <= keep + 1


def test_a_log_that_fits_is_kept_whole() -> None:
    body = NODE_SPEC.encode()
    keeper = LogKeeper(MAX_LOG_CHARS)
    keeper.feed(body[:100])
    keeper.feed(body[100:])
    assert keeper.result() == body


def test_a_log_without_its_failing_step_in_view_keeps_its_tail_only() -> None:
    # No error before the cleanup: nothing says where the failure was, so the tail is kept.
    lines = [f"2026-12-03T14:00:00.0000000Z line {i}" for i in range(400)]
    lines += ["2026-12-03T14:00:01.0000000Z Post job cleanup."]
    body = ("\n".join(lines) + "\n").encode()
    keeper = LogKeeper(2000)
    keeper.feed(body)
    kept = keeper.result()
    assert kept.startswith(b"\n")
    assert b"##[plotroom]" not in kept
    assert kept.endswith(b"Post job cleanup.\n")
    assert len(kept) <= 2001


def test_the_window_holds_the_log_from_the_first_failure_of_the_step_that_failed() -> None:
    # An earlier step that errored but let the job go on is not the failure; the last one is.
    def line(i: int, text: str) -> str:
        return f"2026-12-03T14:00:{i // 100:02d}.{i % 100:07d}Z {text}"

    body = [
        "##[group]Run first",
        "##[endgroup]",
        "FAIL allowed to fail",
        "##[error]first step failed but continues",
        "##[group]Run second",
        "echo mentions an error but is the script",
        "##[endgroup]",
        *(f"passing {i}" for i in range(300)),
        "\u2718  9 [chromium] \u203a a.spec.ts:2:1 \u203a the spec that fails first (9ms)",
        *(f"detail {i}" for i in range(300)),
        "##[error]Process completed with exit code 1.",
        "Post job cleanup.",
    ]
    text = "\n".join(line(i, t) for i, t in enumerate(body)) + "\n"
    keeper = LogKeeper(3000, window=1000)
    keeper.feed(text.encode())
    kept = keeper.result().decode().split("\n", 1)[1]
    lines, failure = failing(kept)
    assert failure.step == "Run second"
    assert "the spec that fails first" in lines[failure.line]
    assert len(kept) <= 3000
    assert "FAIL allowed to fail" not in kept


def test_a_runners_mark_outranks_an_earlier_noise_line_when_the_window_starts() -> None:
    # A web server prints "error" noise before the tests; more passing lines than the window holds
    # follow it; then the first failed spec, then details long enough to push it out of the tail.
    def stamp(i: int, text: str) -> str:
        return f"2026-12-03T14:00:{i // 1000:02d}.{i % 1000:03d}0000Z {text}"

    body = [
        "##[group]Run npx playwright test",
        "##[endgroup]",
        "[WebServer] error: favicon.ico 404",
        *(f"  ✓  {n} [chromium] › a.spec.ts:1:1 › case {n} (3ms)" for n in range(1, 301)),
        "  ✘  301 [chromium] › a.spec.ts:2:1 › the spec that fails first (9ms)",
        *(f"  ✓  {n} [chromium] › a.spec.ts:1:1 › case {n} (3ms)" for n in range(302, 400)),
        *(f"      filler line {n}" for n in range(300)),
        "  1) [chromium] › a.spec.ts:2:1 › the spec that fails first ───────",
        "    Error: expected 1 to be 2",
        *(f"      filler line {n}" for n in range(300)),
        "##[error]Process completed with exit code 1.",
        "Post job cleanup.",
    ]
    text = "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"
    keeper = LogKeeper(8000, window=2000)
    keeper.feed(text.encode())
    kept = keeper.result().decode().split("\n", 1)[1]
    assert "##[plotroom]" in kept
    lines, failure = failing(kept)
    assert "the spec that fails first" in lines[failure.line]
    assert "favicon" not in lines[failure.line]
    assert failure.step == "Run npx playwright test"


def test_a_plain_steps_progress_line_that_reports_an_error_is_still_found() -> None:
    # "[3/9]" and "ok 3" are only passing lines in a test runner's own shape.
    log = "\n".join(
        [
            "2026-12-03T14:00:00.0000000Z ##[group]Run ninja",
            "2026-12-03T14:00:00.0000001Z ##[endgroup]",
            "2026-12-03T14:00:01.0000000Z [2/9] Building CXX object a.o",
            "2026-12-03T14:00:02.0000000Z [3/9] error: unknown type name 'foo'",
            "2026-12-03T14:00:03.0000000Z ok 4 files linted, 1 failed",
            "2026-12-03T14:00:04.0000000Z ##[error]Process completed with exit code 1.",
            "2026-12-03T14:00:05.0000000Z Post job cleanup.",
        ]
    )
    lines, failure = failing(log)
    assert lines[failure.line] == "[3/9] error: unknown type name 'foo'"


def test_a_plain_steps_check_mark_summary_does_not_outrank_its_own_error_line() -> None:
    # eslint ends with a heavy-X summary; the first error line is the lint error above it.
    log = "\n".join(
        [
            "2026-12-03T14:00:00.0000000Z ##[group]Run npx eslint .",
            "2026-12-03T14:00:00.0000001Z ##[endgroup]",
            "2026-12-03T14:00:01.0000000Z /src/a.js",
            "2026-12-03T14:00:01.0000001Z   1:5  error  'x' is defined but never used  no-unused-vars",
            "2026-12-03T14:00:02.0000000Z ✖ 1 problem (1 error, 0 warnings)",
            "2026-12-03T14:00:03.0000000Z ##[error]Process completed with exit code 1.",
            "2026-12-03T14:00:04.0000000Z Post job cleanup.",
        ]
    )
    lines, failure = failing(log)
    assert lines[failure.line].startswith("1:5  error")
    assert log_excerpt(log).splitlines()[0].startswith("1:5  error")


def test_tap_todo_and_skip_directives_and_skipped_specs_are_not_failures() -> None:
    log = "\n".join(
        [
            "2026-12-03T14:00:00.0000000Z ##[group]Run node --test",
            "2026-12-03T14:00:00.0000001Z ##[endgroup]",
            "2026-12-03T14:00:01.0000000Z not ok 2 - retries after an error # TODO not built yet",
            "2026-12-03T14:00:01.0000001Z ok 3 - fails over # SKIP",
            "2026-12-03T14:00:01.0000002Z -  4 [chromium] \u203a a.spec.ts:3:1 \u203a error pages",
            "2026-12-03T14:00:01.0000003Z \u2139 fail 0",
            "2026-12-03T14:00:02.0000000Z fatal: disk full",
            "2026-12-03T14:00:03.0000000Z ##[error]Process completed with exit code 1.",
            "2026-12-03T14:00:04.0000000Z Post job cleanup.",
        ]
    )
    lines, failure = failing(log)
    assert lines[failure.line] == "fatal: disk full"
    assert failure.tests == ()


def test_a_node_info_count_of_failures_is_not_a_passing_line() -> None:
    log = "\n".join(
        [
            "2026-12-03T14:00:00.0000000Z ##[group]Run node --test",
            "2026-12-03T14:00:00.0000001Z ##[endgroup]",
            "2026-12-03T14:00:01.0000000Z \u2139 tests 9",
            "2026-12-03T14:00:01.0000001Z \u2139 fail 2",
            "2026-12-03T14:00:03.0000000Z ##[error]Process completed with exit code 1.",
            "2026-12-03T14:00:04.0000000Z Post job cleanup.",
        ]
    )
    lines, failure = failing(log)
    assert lines[failure.line] == "\u2139 fail 2"


def test_a_huge_step_header_and_a_wide_first_failure_line_stay_within_the_budget() -> None:
    def stamp(i: int, text: str) -> str:
        return f"2026-12-03T14:00:{i // 1000:02d}.{i % 1000:03d}0000Z {text}"

    body = [
        "##[group]Run " + "echo long; " * 400,
        "##[endgroup]",
        "error: " + "{" * 5000,  # wider than the window: anchors nothing
        *(f"passing {n}" for n in range(300)),
        "\u2718  9 [chromium] \u203a a.spec.ts:2:1 \u203a the spec that fails first (9ms)",
        *(f"detail {n}" for n in range(600)),
        "##[error]Process completed with exit code 1.",
        "Post job cleanup.",
    ]
    text = "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"
    keeper = LogKeeper(6000, window=1000)
    keeper.feed(text.encode())
    kept = keeper.result()
    assert len(kept) <= 6001
    lines, failure = failing(kept.decode().split("\n", 1)[1])
    assert "the spec that fails first" in lines[failure.line]


def test_a_log_cut_before_its_blocks_lists_every_spec_the_list_reporter_marked() -> None:
    lines = PLAYWRIGHT["list"].splitlines()
    first_block = next(i for i, line in enumerate(lines) if FIRST_FAILURE in line)
    second_block = next(i for i, line in enumerate(lines) if " 2) [chromium]" in line)
    cut = "\n".join(lines[:first_block] + lines[second_block:])
    found_lines, failure = failing(cut)
    assert "opens the order history" in found_lines[failure.line]
    # In log order, without the reporter's duration, each once even where a block repeats it.
    assert failure.tests == (
        "[chromium] › tests/shop.spec.js:16:3 › shop › opens the order history",
        "[chromium] › tests/shop.spec.js:20:3 › shop › shows the total",
    )


def test_failing_test_ids_are_capped_without_reading_every_line_for_them() -> None:
    lines = [
        "2026-12-03T14:00:00.0000000Z ##[group]Run pytest",
        "2026-12-03T14:00:00.0000001Z ##[endgroup]",
    ]
    lines += [
        f"2026-12-03T14:00:01.0000000Z FAILED tests/test_x.py::test_{i} - boom" for i in range(5000)
    ]
    lines += ["2026-12-03T14:00:02.0000000Z ##[error]Process completed with exit code 1."]
    failure = locate_failure("\n".join(lines))
    assert failure is not None
    assert len(failure.tests) == 20
    assert failure.tests[0] == "tests/test_x.py::test_0"


def test_the_yaml_block_of_a_todo_test_is_not_a_failure() -> None:
    log = "\n".join(
        [
            "2026-12-03T14:00:00.0000000Z ##[group]Run node --test",
            "2026-12-03T14:00:00.0000001Z ##[endgroup]",
            "2026-12-03T14:00:01.0000000Z not ok 2 - not built yet # TODO",
            "2026-12-03T14:00:01.0000001Z   ---",
            "2026-12-03T14:00:01.0000002Z   error: 'expected 1 to equal 2'",
            "2026-12-03T14:00:01.0000003Z   ...",
            "2026-12-03T14:00:02.0000000Z fatal: disk full",
            "2026-12-03T14:00:03.0000000Z ##[error]Process completed with exit code 1.",
            "2026-12-03T14:00:04.0000000Z Post job cleanup.",
        ]
    )
    lines, failure = failing(log)
    assert lines[failure.line] == "fatal: disk full"
    # A long log is kept from that line, not from the excused block.
    long_log = log.replace(
        "fatal: disk full",
        "\n".join(f"padding {i}" for i in range(400))
        + "\n"
        + "2026-12-03T14:00:02.0000000Z fatal: disk full",
    )
    keeper = LogKeeper(3000, window=800)
    keeper.feed((long_log + "\n").encode())
    kept = keeper.result().decode().split("\n", 1)[1]
    kept_lines, kept_failure = failing(kept)
    assert kept_lines[kept_failure.line] == "fatal: disk full"


def test_the_failing_steps_error_line_is_kept_when_the_cleanup_that_follows_is_long() -> None:
    def stamp(i: int, text: str) -> str:
        return f"2026-12-03T14:00:{i // 1000:02d}.{i % 1000:03d}0000Z {text}"

    body = [
        "##[group]Run npx playwright test",
        "##[endgroup]",
        "✘  1 [chromium] › a.spec.ts:2:1 › the spec that fails first (9ms)",
        *(f"detail {n}" for n in range(200)),
        "##[error]Process completed with exit code 1.",
        "##[group]Run actions/upload-artifact@v4",
        "##[endgroup]",
        *(f"uploading {n}" for n in range(800)),
        "Post job cleanup.",
        "cleaning up",
    ]
    text = "\n".join(stamp(i, line) for i, line in enumerate(body)) + "\n"
    keeper = LogKeeper(6000, window=1500)
    keeper.feed(text.encode())
    kept = keeper.result().decode().split("\n", 1)[1]
    assert kept.count("##[error]Process completed") == 1
    lines, failure = failing(kept)
    assert failure.step == "Run npx playwright test"
    assert failure.at is not None
    assert "the spec that fails first" in lines[failure.line]


@pytest.mark.parametrize("extra", [b"\n", b"x\n", b"xx\n"])
def test_a_log_cut_by_one_short_line_is_still_reported_as_cut(extra: bytes) -> None:
    # The stand-in line for the cut adds a byte; the result must still be shorter than the log.
    keep = 100
    body = extra + (b"y" * 49 + b"\n") * 2
    keeper = LogKeeper(keep)
    for start in range(0, len(body), 7):
        keeper.feed(body[start : start + 7])
    kept = keeper.result()
    if len(body) > keep:
        assert len(kept) < len(body)
    else:
        assert kept == body
