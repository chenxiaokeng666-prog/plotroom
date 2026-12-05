---
id: 38
type: story
title: "A checklist step can close as soon as GitHub confirms the merge"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "408"
remote: "https://github.com/mgd43b/plotroom/issues/408"
tracker_status: backlog
---

# A checklist step can close as soon as GitHub confirms the merge

## Description

A lane's checklist becomes active only once the projection sees its PR merged (`activate_checklist`, `src/plotroom/core/lanes.py`). Until then `complete_checklist_step` (`src/plotroom/core/checklists.py`) refuses with "the lane has no active checklist", so an orchestrator that runs a post-merge step right after the merge waits up to one poll (300 s in the trial) to close it. `lane_ready` already confirms a head live before the next poll (#368).

Asked by a consumer's orchestrator in a trial on 0.4.4, 2026-12-05.

## Acceptance Criteria

1. **A close right after a merge succeeds**
   **Given** a lane whose PR GitHub reports merged and whose projection has not seen the merge yet
   **When** a checklist step is closed
   **Then** Plotroom confirms the merge live (as `lane_ready` confirms a head), activates the checklist and closes the step, or queues the close and applies it when the merge is projected, and says which it did
2. **An unmerged PR still refuses**
   **Given** a lane whose PR is not merged
   **When** a step is closed
   **Then** it is refused, as today, and says the PR is not merged
3. **GitHub unavailable**
   **Given** a live confirm that fails
   **When** a step is closed
   **Then** the refusal says the merge could not be confirmed, and nothing changes
4. **Tests and docs**
   **Given** the test suite and the checklist docs
   **When** a reader looks up when a step can close
   **Then** tests that fail before the change cover 1 to 3, and the docs say so

## References

- src/plotroom/core/checklists.py
- src/plotroom/core/lanes.py
- related: #368
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
