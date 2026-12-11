---
id: 70
type: bug
title: "Two lanes can hold the same issue through different references"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "465"
remote: "https://github.com/mgd43b/plotroom/issues/465"
tracker_status: backlog
---

# Two lanes can hold the same issue through different references

## Description

Plotroom reads both `#42` and `owner/repository#42` as the same issue of the project's repository. Lane assignment compares the raw reference text, so the orchestrator can give an issue another lane already holds to a second lane, without a refusal.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. In a project for `sample/project`, start an unfinished lane holding `#42`.
2. Start a second lane with `#42`, then a third with `sample/project#42`.

Actual: the second is refused; the third succeeds.

Expected: both are refused.

Reproduced on main `9a98895` in a ledger test: `DID NOT RAISE LedgerError`.

## Cause Hypothesis

Held work items are keyed by their raw text; references are not resolved to the project's issue before the comparison.

## Acceptance Criteria

1. **Any reference to a held issue is refused**
   **Given** an unfinished lane holding an issue by one supported reference
   **When** another lane is started with another supported reference to the same issue
   **Then** the start is refused naming the holder
2. **Other repositories stay distinct**
   **Given** a reference to the same number in another repository
   **When** a lane is started with it
   **Then** it is not refused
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Two lanes can claim the same issue using different supported references"
- Work-item assignment — docs/tools.md, `lane_start`
- Issue references — docs/features.md, "Operator goals"

## Notes

- Open question: whether a bare `42` from the Issues mirror is a third alias depends on the work-item source; settle it during the build.
- Code locations, for the builder: `_held_items` in `src/plotroom/core/lanes.py`; `work_item_holders` in `src/plotroom/adapters/store_sqlite/work_items_sql.py`; `issue_number` in `src/plotroom/core/goal_projection.py`.
- Risk: medium, because a wrong key can refuse a valid assignment.
