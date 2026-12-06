---
id: 47
type: bug
title: "A lane's waiting note survives its PR's merge"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "425"
remote: "https://github.com/mgd43b/plotroom/issues/425"
tracker_status: backlog
---

# A lane's waiting note survives its PR's merge

## Description

Only `lane_update`, `lane_ready` and `lane_archive` change a lane's `waiting_on` (`src/plotroom/core/lanes.py`). When the lane's PR merges, `refresh_ready_lanes` returns the lane to `active` and keeps `waiting_on`. So a merged lane still says it waits on someone for work that is done.

Seen in a trial on a private consumer repository on 2026-12-06 on 0.5.2. Two merged lanes still showed a waiting note the orchestrator had set before the merge.

## Acceptance Criteria

1. **A merge clears the note**
   **Given** a ready lane with `waiting_on` set
   **When** its PR merges and the daemon records the merge
   **Then** the lane's `waiting_on` is empty, and the change is recorded as an event
2. **Other moves keep it**
   **Given** a lane with `waiting_on` set whose PR is still open
   **When** the daemon polls
   **Then** `waiting_on` is unchanged
3. **Tests and docs**
   **Given** the test suite and the lane docs
   **When** a reader looks up when a waiting note clears
   **Then** tests that fail before the fix cover 1 and 2, and the docs say it

## References

- src/plotroom/core/lanes.py
- related: #382
- found in a trial on 0.5.2, 2026-12-06

## Notes

- Decision: 2026-12-06, filed on mgd43b's go-ahead: "File all five".
