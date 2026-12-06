---
id: 45
type: story
title: "A merged lane's open post-merge steps remind their owner and can move to another lane"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "423"
remote: "https://github.com/mgd43b/plotroom/issues/423"
tracker_status: backlog
---

# A merged lane's open post-merge steps remind their owner and can move to another lane

## Description

After a lane's PR merges, its checklist steps stay open until each is closed or the lane is archived. The `lane_merged` item that tells the lane's worker to run them (`src/plotroom/core/lane_merge_notice.py`) is the only reminder. Once anyone acknowledges it, nothing reminds the step's owner again. `ack_kind` can clear every `lane_merged` item at once while their steps are still open. No trigger condition is time based, so no digest can be built either. A step that belongs to other work can only be closed with a "tracked as" note; it cannot move to that work's lane.

Seen in a trial on a private consumer repository on 2026-12-06 on 0.5.2. 12 merged lanes held about 40 open owner steps until they were reconciled by hand. Most were done and had never been closed. The orchestrator's `ack_kind` had cleared the `lane_merged` items while steps were still open.

## Acceptance Criteria

1. **Open steps keep a reminder**
   **Given** a merged lane with open checklist steps
   **When** its `lane_merged` item is acknowledged, one at a time or through `ack_kind`, and the steps stay open
   **Then** the steps' owner is reminded again, on a bounded and documented schedule, until the steps close or the lane is archived
2. **A step moves to another lane**
   **Given** an open step of a merged lane and another active lane
   **When** the orchestrator moves the step to that lane
   **Then** the step is open on the new lane, closed on the old one with a reference to the move, and the move is recorded as an event
3. **Closed steps stay quiet**
   **Given** a merged lane whose steps are all closed
   **When** the daemon polls
   **Then** no reminder is raised
4. **Tests and docs**
   **Given** the test suite and the checklist docs
   **When** a reader looks up what happens to open steps after a merge
   **Then** tests that fail before the change cover 1 to 3, and the docs describe the reminder and the move

## References

- src/plotroom/core/lane_merge_notice.py
- src/plotroom/core/checklists.py
- src/plotroom/core/next_items.py
- related: #382, #408, #410
- found in a trial on 0.5.2, 2026-12-06

## Notes

- Decision: 2026-12-06, filed on mgd43b's go-ahead: "File all five".
