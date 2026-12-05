---
id: 39
type: story
title: "lane_start names the assigned items, and a finished lane releases its items"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "412"
remote: "https://github.com/mgd43b/plotroom/issues/412"
tracker_status: backlog
---

# lane_start names the assigned items, and a finished lane releases its items

## Description

`start_lane` (`src/plotroom/core/lanes.py`) refuses with "one or more work items are already assigned" and names neither the item nor the lane holding it. Every lane that is not archived keeps its work items, including lanes whose PR merged and whose checklist is done. So an orchestrator has to find and archive the holder by hand before it can start the next lane on the same item.

Asked by a consumer's orchestrator in a trial on 0.4.4, 2026-12-05. Close to #382 (a merged lane looks unmerged and may get no archive proposal).

## Acceptance Criteria

1. **The refusal names item and lane**
   **Given** a work item held by another lane
   **When** `lane_start` asks for it
   **Then** the refusal names each conflicting item and the lane that holds it
2. **A finished lane releases its items**
   **Given** a lane whose PR merged and whose checklist has no open steps
   **When** another lane asks for one of its items
   **Then** the item is free to assign, or the refusal names the finished lane and its archive proposal is open; the PR says which was chosen
3. **An unfinished lane keeps its items**
   **Given** a lane whose PR has not merged, or whose checklist has open steps
   **When** another lane asks for one of its items
   **Then** it is refused, as today, with the names from 1
4. **Tests and docs**
   **Given** the test suite and the lane docs
   **When** a reader looks up when an item is released
   **Then** tests that fail before the change cover 1 to 3, and the docs say so

## References

- src/plotroom/core/lanes.py
- src/plotroom/core/checklists.py
- related: #382
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
