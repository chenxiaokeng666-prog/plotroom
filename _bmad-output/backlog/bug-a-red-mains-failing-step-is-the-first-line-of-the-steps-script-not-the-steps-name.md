---
id: 33
type: bug
title: "A red main's failing step is the first line of the step's script, not the step's name"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "404"
remote: "https://github.com/mgd43b/plotroom/issues/404"
tracker_status: backlog
---

# A red main's failing step is the first line of the step's script, not the step's name

## Description

A red-main item names the step each failed job failed at (`failing_step` in the item's jobs and in its root cause, `src/plotroom/core/main_red.py`). `locate_failure` in `src/plotroom/core/job_failure.py` takes it from the job log's group header that opens the step. For a `run:` step that header is "Run " plus the first line of the step's script, cut to `STEP_WIDTH`, not the `name:` the workflow gives the step.

Seen live on 0.4.3 in a private consumer repository on 2026-12-05: in one red main, all 9 failed jobs had a `failing_step`, and none of the 9 matched the step's name in the workflow. On 7 image jobs the script's first line is a comment, so the value reads as a sentence from the script. On the other 2 it is the command or the script's opening line. A reader can't find the step in the workflow or in the Actions UI by that value.

The Actions jobs API already lists each job's steps with their `name`, `number` and `conclusion`. `_workflow_jobs` in `src/plotroom/adapters/github/ci.py` reads those job rows but doesn't keep the steps.

## Acceptance Criteria

1. **The failing step is the workflow's step**
   **Given** a failed job whose jobs-API row lists a step with conclusion `failure`
   **When** the red-main item is built
   **Then** `failing_step` is that step's name as the jobs API gives it (the workflow's `name:`, or GitHub's default when the step has none), for the job and for the root cause
2. **The log still places the failure**
   **Given** the same job and its log
   **When** the item is built
   **Then** the excerpt, its line and the failing tests come from the log as today. When the step the log places the failure in differs from the API's failed step, the API's step is named and the log's header is not
3. **Falls back without step data**
   **Given** a failed job whose row has no steps, or no step with conclusion `failure`
   **When** the item is built
   **Then** `failing_step` falls back to the log's header, as today
4. **Tests and docs**
   **Given** the test suite and the docs that describe a red-main item
   **When** a reader looks up what `failing_step` holds
   **Then** tests that fail before the fix cover 1 to 3, and the docs say where the name comes from

## References

- src/plotroom/core/job_failure.py
- src/plotroom/core/main_red.py
- src/plotroom/adapters/github/ci.py
- tests/test_main_red.py
- tests/test_actions_log_failure.py
- found in a trial on 0.4.3, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "Yes, file it".
