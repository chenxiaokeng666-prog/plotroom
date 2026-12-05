---
id: 31
type: bug
title: "Merged pull requests keep re-reading JUnit reports their workflow never uploads"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "397"
remote: "https://github.com/mgd43b/plotroom/issues/397"
tracker_status: backlog
---

# Merged pull requests keep re-reading JUnit reports their workflow never uploads

## Description

Migration 0029 and #381 re-read the JUnit of a merged pull request's checks in later detail passes, up to a bounded number of passes, so that deferred reads finish after the merge. When a check's attempt uploaded no reserved artifact, `JUnitReader.evidence` (`src/plotroom/adapters/github/junit.py`) returns no evidence and `src/plotroom/adapters/github/ci.py` treats it as a miss to read again (`JUNIT_MISS_REFRESHES`). Once the attempt has completed, though, no artifact can be added to it, so the answer cannot change.

In a trial on 0.4.1/0.4.2, 69 merged pull requests were still held at pass 2 to 4 of 30, with 284 open JUnit reads on their heads (94 deferred, 141 retry_deferred, 49 unavailable). For 67 of the 69, the head's own workflow has no report upload step. With about 2 merged-PR detail reads per 300 s poll, an estimate from the code (not observed) is about 3 days before they are released. The reads spend GitHub requests and the per-poll lookup budget that open pull requests need.

## Acceptance Criteria

1. **No report on a finished attempt is final**
   **Given** a check whose run attempt has completed and has no reserved JUnit artifact for the check's job
   **When** Plotroom reads the check's JUnit
   **Then** the check records a final "no report" state and is not read again
2. **A running attempt is still read again**
   **Given** a check whose run attempt is still queued or running and has no artifact yet
   **When** Plotroom reads the check's JUnit
   **Then** it is read again within the existing refresh limits
3. **A merged pull request is released once nothing is left to read**
   **Given** a merged pull request whose checks all hold final JUnit states
   **When** the next detail pass runs
   **Then** it is no longer held for JUnit re-reads, whatever pass it is on
4. **Stores from earlier versions catch up**
   **Given** a store with merged pull requests held for re-reads of checks that uploaded no report
   **When** the upgraded daemon runs
   **Then** those checks become final on their next read without spending the remaining passes
5. **Tests and docs**
   **Given** the test suite and `docs/features.md`
   **When** a reader looks up which JUnit states are final
   **Then** tests that fail before the fix cover 1 to 4, and the docs list "no report" among the final states

## References

- src/plotroom/adapters/github/junit.py
- src/plotroom/adapters/github/ci.py
- src/plotroom/adapters/store_sqlite/migrations/versions/0029_reread_merged_junit.py
- docs/features.md
- related: #381, #393
- found in a trial on 0.4.1/0.4.2, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all three".
- The build checks how the run attempt's completion is known without extra requests per check; the job read added for #393 already returns the job's status.
