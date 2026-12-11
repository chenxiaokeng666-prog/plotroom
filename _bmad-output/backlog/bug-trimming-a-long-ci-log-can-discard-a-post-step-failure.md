---
id: 69
type: bug
title: "Trimming a long CI log can discard the failure of a post-action step"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "464"
remote: "https://github.com/mgd43b/plotroom/issues/464"
tracker_status: backlog
---

# Trimming a long CI log can discard the failure of a post-action step

## Description

When every normal step passes and a post-action step fails, failure location reads the error after `Post job cleanup.` as that step's failure. The streaming log keeper stops looking for failures at that line, so a verbose cleanup pushes the step and its first error out of the kept window. The kept log then names no failing step.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Feed an Actions-style log of about 410 KB, whose only error is in a post step after `Post job cleanup.`, through the log keeper at the real 256 KiB cap.
2. Locate the failure in the kept copy.

Actual: the full log names `Post Run finalizer` and `fatal finalizer error`; the kept copy holds routine progress and names no step.

Expected: the kept copy holds the post step's start and first error, as it does for a short log.

Reproduced on main `9a98895` in a unit test: `kept log names step None`.

## Cause Hypothesis

The keeper sets a cleanup flag at the first `Post job cleanup.` line and from then on skips every line when choosing what to keep, while failure location still reads a post step's own error.

## Acceptance Criteria

1. **The post step's failure is kept**
   **Given** a long log whose only failure is in a post step
   **When** it is trimmed to the cap
   **Then** the kept log names that step and its first error
2. **A normal step's failure still wins**
   **Given** a log with a failing normal step and a failing post step
   **When** it is trimmed
   **Then** the kept log names the normal step, as before
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Trimming a long CI log can discard the actual failure in a post-action step"
- Log retention contract — docs/tools.md, "How much of a job log is kept"
- Related — https://github.com/mgd43b/plotroom/issues/305, https://github.com/mgd43b/plotroom/issues/306

## Notes

- Code locations, for the builder: `LogKeeper` in `src/plotroom/core/log_keeper.py`; the post-step reading in `locate_failure`, `src/plotroom/core/job_failure.py`.
- Risk: medium, because a wrong keeper can drop the failure it exists to keep.
