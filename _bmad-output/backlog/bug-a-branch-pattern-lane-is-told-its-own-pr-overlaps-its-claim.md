---
id: 62
type: bug
title: "A branch-pattern lane is told its own PR overlaps its claim"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "457"
remote: "https://github.com/mgd43b/plotroom/issues/457"
tracker_status: backlog
---

# A branch-pattern lane is told its own PR overlaps its claim

## Description

The merge gate and session binding recognize a PR whose branch matches a lane's `branch_pattern`. PR intake and claim-overlap reconciliation look a lane up by its exact branch only. Before the lane binds to the PR's branch, its `github.pr_opened` event has no lane, and the board tells the orchestrator that the lane's own PR overlaps the lane's claim.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Start a lane on `topic/initial` with pattern `topic/*`, claiming `src/**`.
2. Poll PR 1 on `topic/new` and PR 2 on `other/branch`, both touching `src/api.py`.

Actual: PR 1's `github.pr_opened` event has no lane, and the board opens overlap items for both PRs.

Expected: PR 1 is attributed to the lane and does not overlap its own claim; only PR 2 does.

Reproduced on main `9a98895` in two ledger tests: `{1: None, 2: None} == {1: 'topic', 2: None}` and `[1, 2] == [2]`.

## Cause Hypothesis

PR intake and overlap reconciliation use the exact-branch lane lookup; the matcher that honors `branch_pattern` is used only by the merge gate and session binding.

## Acceptance Criteria

1. **A pattern lane owns its PR**
   **Given** a lane whose pattern matches an open PR's branch, and no other lane matching it
   **When** the PR is polled
   **Then** its events carry the lane, and it raises no overlap with that lane's claim
2. **Other PRs still overlap**
   **Given** a PR on a branch no lane matches
   **When** it touches a claimed path
   **Then** the overlap is raised as before
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## Boundaries

- When two lanes' patterns match one branch, no lane is inferred, as the merge gate already decides.

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A branch-pattern lane can be told its own PR overlaps its claim"
- Lanes and branches — docs/running.md, "Key each lane to the branch its pull request comes from"
- Related — https://github.com/mgd43b/plotroom/issues/422, https://github.com/mgd43b/plotroom/issues/411

## Notes

- Code locations, for the builder: `branch_lane` in `src/plotroom/adapters/store_sqlite/lanes_sql.py`; `infer_lane` in `src/plotroom/core/lanes.py`; `owning_lane` in `src/plotroom/core/merge_lane.py`; the overlap lookup in `src/plotroom/core/pull_overlaps.py`.
- Risk: medium, because a wrong owner can attribute a PR to the wrong lane.
