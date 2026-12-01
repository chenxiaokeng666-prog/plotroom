---
title: 'ci_log opens at the failure; main_red names the root-cause job'
type: feature
ticket: 'story-open-a-failing-job-s-log-at-the-failure'
created: '2026-12-01'
status: built
baseline_revision: '8c9ecf2b076c635ece6aa995247ecaf6c403baaf'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `ci_log` pages a kept log from line 1, so reaching a failure in a 1,200-line log means paging through it, and the item does not say which of many failing jobs started the failure.

**Approach:** `ci_log` takes `at` (`start`, `step`, `failure`) and always reports `step_offset` and `failure_offset`; the item names the job that failed first, with its failing step and test ids.

## Boundaries & Constraints

**Always:** One reading of the log for both (#305's `locate_failure`). Pages still fit the token budget, including the new header fields.

**Never:** Change what `offset` means, or name a root cause when the logs do not settle it.

</frozen-after-approval>

## Code Map

- `src/plotroom/core/snapshot.py` -- `render_job_log(..., at=)`, `LOG_STARTS`
- `src/plotroom/adapters/mcp/server.py` -- `ci_log` argument `at`
- `src/plotroom/core/main_red.py` -- `root_cause`, item action text
- `tests/test_main_red.py`, `tests/test_transport_contract.py`

## Tasks & Acceptance

- Given a 1,200-line fixture log, when `ci_log(at="failure")` is called, then the first page starts at the first error line; `at="step"` starts at the failing step.
- Given `at` other than start with a nonzero `offset`, or an unknown `at`, then the call is refused as invalid. A log with no recognizable failure starts at `offset` whatever `at` says.
- **Root cause (settled here):** among the listed jobs, the one whose failing step's `##[error]` was logged earliest, named only when every listed job has a located failure with a logged time and the earliest is strictly earlier. Jobs beyond the ten listed have no kept log and are not compared. The item gets `root_cause: {job, name, failing_step, tests}`. Given a fixture run of 11 failing jobs, one failing first on a test, then the item names that job and test id and every listed job names its step.

## Implementation Notes

- Offsets are segment offsets, like `offset`; a long line spans several, and the marks point at the first segment of the line.
- Parallel jobs of one run fail independently, so "failed first" is a heuristic. It is labelled by the field and by this note, and a tie names nobody.

## Verification

**Commands:**
- `uv run pytest -q tests/test_main_red.py tests/test_transport_contract.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the lane.

- medium, patched: `root_cause` named a job while a listed job had no kept log; every listed job must now have a located failure with a time; `test_no_root_cause_is_named_while_a_listed_job_has_no_located_failure`.
- medium, patched: the time compared was the first error-looking line's, so noise could win; it is the failing step's `##[error]` time.
- accepted, documented: "first failure" is a heuristic for a root cause; the field keeps the ticket's name, and the plan and `docs/tools.md` say how it is chosen and that jobs beyond the ten listed are not compared.
- Kody review, patched: a failure with no `##[error]` mark took its time from the first error-looking line, so a stray warning could rank a job; `Failure.at` is now the mark's time only; `test_a_stray_error_line_without_a_failure_mark_cannot_rank_a_job`.
- Kody review, patched: failed-test collection kept scanning past the 20 it returns, with a membership check on a growing list; it stops at the cap; `test_only_the_first_twenty_failed_tests_are_collected`.
