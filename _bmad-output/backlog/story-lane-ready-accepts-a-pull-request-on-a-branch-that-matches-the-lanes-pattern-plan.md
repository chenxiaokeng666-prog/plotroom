---
title: "lane_ready accepts a pull request on a branch that matches the lane's pattern"
type: feature
ticket: '36'
created: '2026-12-05'
status: built
baseline_revision: '05090fd2d7581c9c10eba6d5f077e91a95c18e25'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `ready_lane` looks for the open PR on `lane.branch` only, so a PR on another branch that matches the lane's `branch_pattern` is refused, and the only way through is to archive the lane and start it again.

**Approach:** When the projection holds the given PR on another branch of the lane's repository that the pattern matches, `lane_ready` runs today's checks against that branch and, on success, binds the lane to it (`lanes.branch` changes, `core.lane_branch_changed` is recorded) before the checklist is declared, so polls and merges follow the new branch. An unprojected PR is confirmed by the existing on-demand read, which now accepts a branch the pattern matches. A new orchestrator command, `lane_branch`, does the same binding for a branch that matches the pattern. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

## Boundaries & Constraints

**Always:** The single-open-PR check runs against the bound branch. Binding is refused when another open lane is bound to that exact branch (the worker's other lanes cannot match it: the pattern is unchanged and `lane_start` refused any lane whose keys could meet it). A pending checklist on the old branch is invalidated and a ready lane goes back to active. A refusal names the branch found and the lane's branch and pattern.

**Never:** Bind a lane without a pattern to another branch. Change the pattern.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Matching PR | PR on `fixture/two`, pattern `fixture/*` | ready, bound to `fixture/two`, event; the merge poll activates the checklist | none |
| Unprojected matching PR | no row, read: open on `fixture/two` | ready, bound | none |
| Not matching | PR on `elsewhere` | refused, names branch, lane branch and pattern | nothing written |
| Orchestrator sets | `lane_branch` to a matching branch | branch changes, event, pending checklist invalidated | none |
| Orchestrator refused | not matching, no pattern, worker caller, blank | refused | nothing written |
| Taken branch | another lane bound to it | refused | nothing written |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lanes.py` -- `_ready_branch`, `rebind_lane`, `set_lane_branch`; `HeadNotProjected.branch_pattern`; `_projection_mismatch` takes the bound branch
- `src/plotroom/core/ledger.py` -- `_read_unprojected_head` accepts a branch the pattern matches
- `src/plotroom/adapters/store_sqlite/lanes_sql.py` -- the lane upsert now writes `branch`
- `src/plotroom/core/catalog.py`, `src/plotroom/adapters/mcp/server.py` -- `lane_branch` command, event kind and tool

## Tasks & Acceptance

**Execution:**
- [x] the files above
- [x] `tests/test_lane_pattern_binding.py` -- the matrix rows; `tests/test_transport_contract.py` lists and calls the new tool
- [x] `docs/running.md`, `docs/features.md`, `docs/tools.md`

## Implementation Notes

- The lane upsert did not write `branch` (it never changed before); without that the binding was lost.
- No migration: `lanes.branch` already exists.

## Verification

**Commands:**
- `uv run pytest -q tests/test_lane_pattern_binding.py tests/test_lane_ready_projection.py tests/test_lanes.py tests/test_lane_binding.py tests/test_transport_contract.py` -- expected: pass
- Before the change, on unchanged source: 9 of the 10 tests in `tests/test_lane_pattern_binding.py` failed; the one that passed is the unseen PR outside the pattern, refused before and after.

## Review Triage Log

One quick lens. high 0, medium 2, low 4, false 0.

- medium, patched: an unprojected PR on a branch outside the pattern was refused without the branch or pattern; the refusal now adds what GitHub showed and the lane's branch and pattern (`test_an_unseen_pr_outside_the_pattern_is_refused`, and `test_a_read_that_is_not_the_lanes_open_pr_is_refused` for a lane without a pattern).
- medium, patched: the docs and the `_read_unprojected_head` docstring said the read needs the lane's branch.
- low, patched: two refusals said "the lane's branch" for a pattern branch the lane is not bound to yet; they name it.
- low, patched: a fork PR on a matching branch was refused as "not the lane's branch or pattern"; it now says the PR is from another repository.
- low, patched: the `lane_ready` tool description now mentions pattern binding.
- low, patched: the worker-overlap check in `rebind_lane` could never fire (the pattern is unchanged, and `lane_start` already refused any overlap with it); removed, with a comment, and the docs no longer list it.
