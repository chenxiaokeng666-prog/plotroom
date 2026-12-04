---
id: 25
type: bug
title: "A rerun's earlier workflow attempt stays in_progress for good"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "384"
remote: "https://github.com/mgd43b/plotroom/issues/384"
tracker_status: backlog
---

# A rerun's earlier workflow attempt stays in_progress for good

## Description

When a workflow run is rerun, Plotroom can keep showing the earlier attempt as `in_progress` long after it failed and the rerun passed. In a trial on 0.4.0 the first attempt of a main run read `in_progress` for about two hours. A failed-then-passed pair of attempts that no poll saw red also goes unnoticed.

## Reproduction

1. Plotroom reads a main run's first attempt while it is running.
2. The attempt fails and the run is rerun; the next poll lists only attempt 2.
3. Attempt 1 stays `in_progress` in the projection, also after attempt 2 completes.

## Cause Hypothesis

`fetch_main` in `src/plotroom/adapters/github/ci.py` reads a preceding attempt only while the current one is unfinished and the preceding one is not cached.

## Acceptance Criteria

1. **A cached unfinished attempt is read again**
   **Given** a cached earlier attempt that is not completed and a later attempt of the same run, finished or not
   **When** main is read
   **Then** the earlier attempt is read again and shows its conclusion
2. **A failed-then-passed pair surfaces**
   **Given** a main run whose rerun passed, whose earlier attempt no poll saw
   **When** main and its checks are read
   **Then** the earlier attempt is read once, and a check that failed then passed raises a flake candidate
3. **A vanished attempt is not asked for every poll**
   **Given** GitHub answers 404 for the earlier attempt
   **When** later polls run
   **Then** it is not requested again and no unfinished row remains
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** tests that fail before the fix cover 1 to 3

## References

- src/plotroom/adapters/github/ci.py (`fetch_main`)
- found in a trial on 0.4.0, 2026-12-04

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
