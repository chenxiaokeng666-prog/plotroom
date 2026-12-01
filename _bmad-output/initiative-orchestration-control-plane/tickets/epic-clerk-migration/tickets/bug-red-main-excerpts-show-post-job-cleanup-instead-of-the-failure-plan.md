---
title: "Red-main excerpts start at the job's failure, not its cleanup"
type: bugfix
ticket: 'bug-red-main-excerpts-show-post-job-cleanup-instead-of-the-failure'
created: '2026-12-01'
status: built
baseline_revision: '8c9ecf2b076c635ece6aa995247ecaf6c403baaf'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A red-main item's per-job excerpt is the last three lines of the job log, which are Actions' post-job cleanup, so the orchestrator learns nothing about the failure.

**Approach:** Read the raw log the way Actions writes it (a `##[group]Run ...` line opens each step, `##[error]` marks the failure, `Post job cleanup.` begins the noise), find the failing step and its first error line, and start the excerpt there.

## Boundaries & Constraints

**Always:** Work from the log already kept (the last 256 KiB); no new fetch, no stored-shape change. A log with no recognizable failure falls back to the lines before the cleanup.

**Never:** Change the annotation or JUnit excerpts, or the `ci_log` tool here (that is #306).

</frozen-after-approval>

## Code Map

- `src/plotroom/core/job_failure.py` -- new: `locate_failure`, `log_lines` (shared with #306)
- `src/plotroom/core/main_red.py` -- `log_excerpt`, `job_report` (`failing_step`, `failing_tests`)
- `tests/test_main_red.py`

## Tasks & Acceptance

**Refined acceptance (settled here; the bug is `refined: false`):**
- The failing step is the last `##[group]Run ...` before the last `##[error]` ahead of the cleanup (an earlier one can be an annotation or a step allowed to fail). ANSI color codes are stripped. The first error line is the first line after that step's header that matches an error pattern (error, fail, fatal, exception, traceback, pytest's `E   `), else the `##[error]` line.
- Given a job log ending in Actions cleanup, when main_red reports it, then the job entry has `failing_step` and a `log_excerpt` of three lines from the first error line, with no cleanup text.
- Given a job with no annotations or JUnit, then it still names `failing_step`; jobs with annotation tests keep their test excerpts and also name the step.
- Given a log with no step header, then no step is named: the excerpt starts at its first error-looking line, or, with none, is the lines before `Post job cleanup.`. The excerpt never runs into the cleanup.

## Implementation Notes

- The step name comes from the log, not the jobs API, because the projection keeps no steps. It reads "Run <first command line>", which is what Actions prints.
- A log cut at the 256 KiB tail can lose the step marker; the excerpt still starts at the first error line.
- `failing_tests` lists `FAILED path::test` and `--- FAIL: name` ids from the failing step when no annotation tests exist.

## Verification

**Commands:**
- `uv run pytest -q tests/test_main_red.py tests/test_transport_contract.py tests/test_github_details.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the lane.

- medium, patched: the excerpt ran past the failing step into the cleanup when the error line sat near the end; it now stops at the cleanup (`Failure.end`); `test_the_excerpt_stops_at_the_cleanup_even_when_the_error_is_the_last_line`.
- medium, patched: the first `##[error]` was taken as the failing step's, so an annotation or a step allowed to fail hid the real one; the last `##[error]` before the cleanup is used; `test_the_failing_step_is_the_last_one_that_errors_not_an_earlier_annotation`.
- medium, patched: ANSI color codes defeated the error and test-id patterns and reached the excerpt; they are stripped; `test_ansi_colors_do_not_hide_the_failure_or_reach_the_excerpt`.
- low, patched: the `log_excerpt` docstring promised a fallback the code lacks; a log that is only cleanup gives an empty excerpt, now stated.
- low, patched: a log with no step header can still start at a stray error-looking line; the plan's wording now says so.
- low, patched: `docs/tools.md` said every job gives a step and excerpt; it now says a job with a kept log, and an excerpt when it has no test evidence.
- Copilot review, patched: a pytest node id with spaces in a parameter was cut at the space; it now ends at ` - message`; `test_a_parametrized_test_id_with_spaces_is_kept_whole`.
- Copilot review, patched: a failure in a post step (its `##[error]` after `Post job cleanup.`) was dropped by the cutoff; when nothing errored before the cleanup, the last error after it counts; `test_a_failure_in_a_post_step_after_the_cleanup_line_is_found`.
