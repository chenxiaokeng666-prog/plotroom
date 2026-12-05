---
id: 36
type: story
title: "lane_ready accepts a pull request on a branch that matches the lane's pattern"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "411"
remote: "https://github.com/mgd43b/plotroom/issues/411"
tracker_status: backlog
---

# lane_ready accepts a pull request on a branch that matches the lane's pattern

## Description

A lane can carry a `branch_pattern` (`src/plotroom/core/lanes.py`), and branch binding already uses it (`src/plotroom/core/lane_binding.py`, `src/plotroom/core/merge_lane.py`). But `ready_lane` looks up the open pull request on `lane.branch` only (`uow.open_branch_pull(repository, lane.branch)`), and so does the ready-lane refresh. A PR whose branch matches the pattern but is not `lane.branch` is refused, and today the only way through is to archive the lane and register it again.

Asked by a consumer's orchestrator in a trial on 0.4.4, 2026-12-05.

## Acceptance Criteria

1. **A matching branch is accepted**
   **Given** a lane with a `branch_pattern` and an open PR whose branch matches it and is not `lane.branch`
   **When** the lane calls `lane_ready` with that PR and head
   **Then** it is accepted with the same checks as today, and the lane is bound to that exact branch from then on
2. **An orchestrator can set the branch**
   **Given** an active lane
   **When** the orchestrator sets its branch to one that matches the pattern
   **Then** the lane's branch changes, the change is recorded as an event, and overlapping-branch checks across lanes still hold
3. **Non-matching branches are still refused**
   **Given** a PR on a branch that matches neither the lane's branch nor its pattern
   **When** `lane_ready` is called
   **Then** it is refused, and the refusal says which branch and pattern were compared
4. **Tests and docs**
   **Given** the test suite and the lane docs
   **When** a reader looks up how a lane binds a branch
   **Then** tests that fail before the change cover 1 to 3, and the docs describe pattern binding

## References

- src/plotroom/core/lanes.py
- src/plotroom/core/lane_binding.py
- src/plotroom/core/merge_lane.py
- src/plotroom/adapters/mcp/server.py
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
