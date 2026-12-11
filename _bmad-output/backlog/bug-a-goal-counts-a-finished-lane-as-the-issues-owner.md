---
id: 71
type: bug
title: "A goal still counts a finished lane as an issue's owner"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "466"
remote: "https://github.com/mgd43b/plotroom/issues/466"
tracker_status: backlog
---

# A goal still counts a finished lane as an issue's owner

## Description

A merged lane whose checklist is complete releases its work items, and the issue can go to a new lane. Goal evaluation links an issue to every lane not yet archived that once held it, so a goal testing lane ownership can be met by the finished lane.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Start a lane holding `#42`, attach an empty checklist and project its PR merge.
2. Reassign `#42` to a new lane.
3. Evaluate a goal that tests each lane's ownership of issue 42.

Actual: both goals are met.

Expected: only the new lane's.

Reproduced on main `9a98895` in a ledger test: the old lane's goal is `done: true`.

## Cause Hypothesis

Goal facts skip only archived lanes; a finished lane, which has released its items, still counts.

## Acceptance Criteria

1. **A finished lane does not own the issue**
   **Given** a finished lane whose items were released, and the issue reassigned
   **When** a goal tests lane ownership of the issue
   **Then** only the current holder satisfies it
2. **A merged lane without a checklist keeps its items**
   **Given** a merged lane with no checklist, not yet archived
   **When** a goal tests lane ownership of its issue
   **Then** that lane still satisfies it, as `lane_start` documents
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A goal still counts a finished lane as the issue's active owner"
- Goal ownership — docs/features.md, "Operator goals" ("active lane ownership")
- Work release — docs/tools.md, `lane_start`
- Related — https://github.com/mgd43b/plotroom/issues/412

## Notes

- Assumption: a finished lane is not an active owner even before its issue is reassigned, matching "active lane ownership"; `idle_worker` keeps counting its items until archive, which is a separate rule.
- Code locations, for the builder: `project_goal_facts` in `src/plotroom/core/goal_projection.py` and its caller in the SQLite store.
- Risk: low, because a wrong rule can mark a goal done early or never.
