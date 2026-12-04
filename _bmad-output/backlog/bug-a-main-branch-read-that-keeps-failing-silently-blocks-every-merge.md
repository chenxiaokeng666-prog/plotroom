---
id: 13
type: bug
title: "A main-branch read that keeps failing silently blocks every merge"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "365"
remote: "https://github.com/mgd43b/plotroom/issues/365"
tracker_status: backlog
---

# A main-branch read that keeps failing silently blocks every merge

## Description

In a trial on 0.3.1, the poller's read of the default branch's CI runs (`main_runs`) failed for about 37 minutes. It logged one warning ("GitHub projection refresh failed", resource `main_runs`) with no exception or status, and then nothing. While the main read was failing, no open PR got a comparison read (`_poll_pull_details` skips it when main is unread). Every merge verdict came back `overlap_unreadable`, and verdicts carried an `as_of` frozen at the first failure, so nothing could reach MERGE. The reads recovered by themselves. The failures overlapped a GitHub Actions incident, which probably caused them, but the operator could not tell that from Plotroom.

## Reproduction

1. Run the poller against a repository with open PRs.
2. Make the main-branch CI read fail repeatedly (a fake returning 5xx or a timeout) for several cycles.
3. The log has one warning with no cause, the row's failure time is not updated, and merge verdicts refuse with `overlap_unreadable` until the read succeeds.

Expected: each failing cycle is visible and says why, and the operator can see that main has been unreadable and for how long.

## Cause Hypothesis

In `src/plotroom/adapters/github/details.py`, `_refresh`'s `except _READ_ERRORS` branch logs and marks the row incomplete only when the previous row was complete, absent or carried a cause. A repeat failure neither logs nor re-stamps, and the warning never includes the exception.

## Acceptance Criteria

1. **Failures say why**
   **Given** a projection read fails with a read error
   **When** it is logged
   **Then** the line names the exception class and, for an HTTP error, the status and endpoint, with no secrets
2. **Repeats stay visible**
   **Given** the same read keeps failing over several cycles
   **When** each cycle runs
   **Then** the row records when the failure started and when it was last seen, and the log says so at a bounded rate (for example the first failure, then once every N minutes), not once ever
3. **The board says main is unreadable**
   **Given** the main-branch read has failed for longer than one poll interval
   **When** a client reads the board or a merge verdict
   **Then** it names the failing read (`main_runs`, the main-branch run list the comparison waits on) and when it began failing, so an operator does not have to infer it from `overlap_unreadable`; main's CI verdict (`main_ci`) keeps reporting its own state separately
4. **Tests and docs**
   **Given** the test suite and `docs/running.md`
   **When** a reader looks up projection failures
   **Then** tests cover 1 to 3 and the docs say what a failing projection read looks like

## References

- src/plotroom/adapters/github/details.py (`_refresh`, `_poll_pull_details`)
- found in a trial on 0.3.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "File all four".
