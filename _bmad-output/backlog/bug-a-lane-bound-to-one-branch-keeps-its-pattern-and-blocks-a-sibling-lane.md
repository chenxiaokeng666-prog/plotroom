---
id: 44
type: bug
title: "A lane bound to one branch keeps its pattern and blocks a sibling lane"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "422"
remote: "https://github.com/mgd43b/plotroom/issues/422"
tracker_status: backlog
---

# A lane bound to one branch keeps its pattern and blocks a sibling lane

## Description

Since #411, `lane_ready` binds a lane that has a `branch_pattern` to the exact branch of the PR it reports (`rebind_lane` in `src/plotroom/core/lanes.py`). The lane keeps its pattern after that, and `overlapping_keys` in `src/plotroom/core/lane_binding.py` still compares the pattern with every other lane's keys. So `lane_start` refuses a new lane whose branch the old pattern could match, even though the old lane now owns only one branch. The pattern also stays after the lane's PR merges.

Seen in a trial on a private consumer repository on 2026-12-06 on 0.5.2. A lane with pattern `claude/topic-7*` was bound to `claude/topic-7-abc`. `lane_start` for a new lane on `claude/topic-7b-xyz` was then refused ("can match the same branch"), and that PR got no checklist. `keys_can_match` is True for `topic-7*` against the new branch, and False for `topic-7-*`.

## Acceptance Criteria

1. **A bound lane claims only its branch**
   **Given** a lane with a `branch_pattern` that `lane_ready` has bound to an exact branch
   **When** `lane_start` asks for a new lane on another branch that the pattern matches
   **Then** it is accepted, and the bound lane's keys hold only its branch
2. **A merged lane stops claiming its pattern**
   **Given** a lane with a `branch_pattern` whose PR has merged
   **When** `lane_start` asks for a new lane on a branch that the pattern matches
   **Then** it is accepted
3. **An unbound pattern still protects**
   **Given** a lane with a `branch_pattern` that is not bound yet
   **When** `lane_start` asks for a new lane on a branch that the pattern matches
   **Then** it is refused as today
4. **Tests and docs**
   **Given** the test suite and the lane docs
   **When** a reader looks up when a pattern stops claiming branches
   **Then** tests that fail before the fix cover 1 to 3, and the docs say it

## References

- src/plotroom/core/lanes.py
- src/plotroom/core/lane_binding.py
- related: #411, #375
- found in a trial on 0.5.2, 2026-12-06

## Notes

- Decision: 2026-12-06, filed on mgd43b's go-ahead: "File all five".
