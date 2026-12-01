---
title: 'Red-main excerpts start at the job's failure, not its cleanup'
type: bugfix
ticket: 'bug-red-main-excerpts-show-post-job-cleanup-instead-of-the-failure'
created: '2026-12-01'
status: built
baseline_revision: '8c9ecf2b076c635ece6aa995247ecaf6c403baaf'
route: full
route_source: auto
risk: medium
review: quick
review_source: auto
lenses_ran: []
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
- The failing step is the last `##[group]Run ...` before the first `##[error]` (or before the cleanup when there is no mark). The first error line is the first line after that step's header that matches an error pattern (error, fail, fatal, exception, traceback, pytest's `E   `), else the `##[error]` line.
- Given a job log ending in Actions cleanup, when main_red reports it, then the job entry has `failing_step` and a `log_excerpt` of three lines from the first error line, with no cleanup text.
- Given a job with no annotations or JUnit, then it still names `failing_step`; jobs with annotation tests keep their test excerpts and also name the step.
- Given a log with no markers, then no step is named and the excerpt is the lines before `Post job cleanup.`.

## Implementation Notes

- The step name comes from the log, not the jobs API, because the projection keeps no steps. It reads "Run <first command line>", which is what Actions prints.
- A log cut at the 256 KiB tail can lose the step marker; the excerpt still starts at the first error line.
- `failing_tests` lists `FAILED path::test` and `--- FAIL: name` ids from the failing step when no annotation tests exist.

## Verification

**Commands:**
- `uv run pytest -q tests/test_main_red.py tests/test_transport_contract.py tests/test_github_details.py` -- expected: pass
