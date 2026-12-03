---
title: 'Find node:test and Playwright failures, and keep the log around the first one'
type: bugfix
ticket: ''
created: '2026-12-03'
status: in-review
baseline_revision: '580e61d82cb1aad820e8f14c945207fedb7d9120'
route: oneshot
route_source: pinned
risk: medium
review: quick
review_source: pinned
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A live check of 0.2.4 on a real red main showed red-main excerpts and `failure_offset`
wrong for node:test (they land on passing `✔` lines whose names hold "error" or "fail") and for
Playwright's list, line and dot reporters (the excerpt is the trailing "Usage:" text). A job log
longer than `MAX_LOG_CHARS` is also kept from its tail only, so a failure earlier than the tail is
lost. Refs #305 and #306.

**Approach:** Read node:test (spec and TAP) and Playwright (list, line, dot) failures by their
structure, as pytest is read, and never take a passing runner line as the first error line. Keep,
from the one download the log already takes, the tail and, when the failing step's first failure is
before the tail, that step's opening line and a window of the log from the first failure, joined by
marker lines that name the missing lines in the full log's numbers.

</frozen-after-approval>

## Implementation Notes

Oneshot: the change is a parser extension plus one new module, with tests built from real tool
output.

- `src/plotroom/core/job_failure.py`: `_PASSING` knows node:test and Playwright passing lines,
  each in its runner's own shape so a plain step's `[3/9] error:` is still read; `_runner_failure`
  and `_runner_tests` read node's "failing tests" section, TAP `not ok` blocks and Playwright's
  numbered blocks and `✘` lines; `block_end` stops a `✘` excerpt at the next test line; helpers
  (`line_text`, `is_failure_line`, `is_runner_marker`, and the step and cleanup predicates) are
  shared with the log keeper so both read a log the same way.
- `src/plotroom/core/log_keeper.py` (new): `LogKeeper` reads the stream once. It holds the last
  `keep` bytes in whole lines and, per step, the opening line and a 64 KiB window that starts at
  the step's first failure-looking line (re-anchored once at a runner's own mark). At the end the
  step holding the last `##[error]` before the cleanup decides: if its first failure is inside the
  tail the result is the tail, as before; if it is before, the result is header + window + shorter
  tail, with `##[plotroom]lines a-b of the job log are not kept` markers. The result starts with an
  empty cut-through line, which `fetch_job_log`'s existing first-line drop removes. Offsets count
  kept lines; the markers carry the full log's numbers.
- `src/plotroom/adapters/github/junit.py` and `job_logs.py`: `download_chunks` streams the body to
  a callback; `job_logs.download_tail` keeps its signature (tests patch it) and feeds a
  `LogKeeper`. One request, same total size.
- `docs/tools.md` and the `ci_log` docstring describe the recognized output and the kept log.
- Tests: `tests/test_runner_failure_logs.py` and real-output fixtures in
  `tests/fixtures/actions_logs/` (node v26 spec and TAP, `@playwright/test` 1.65 list, line, dot,
  and a 513 KB list log as `.gz`), each wrapped as an Actions raw log.

Rejected: a second Range request to fetch the failure (the failure's position is unknown until the
stream has been read); recording step offsets for a Range read; changing `render_job_log` offsets
(paging stays correct against the kept text, and the markers say what is missing).

## Review Triage Log

## Verification

**Commands:**
- `uv run ruff check . && uv run ruff format --check . && uv run pyright` -- expected: clean
- `uv run pytest tests/test_runner_failure_logs.py tests/test_actions_log_failure.py tests/test_main_red.py` -- expected: pass
- `uv run pytest` -- expected: pass (once)
