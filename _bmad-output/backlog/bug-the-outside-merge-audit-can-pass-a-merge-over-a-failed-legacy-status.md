---
id: 68
type: bug
title: "The outside-merge audit can pass a merge over a failed legacy commit status"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "463"
remote: "https://github.com/mgd43b/plotroom/issues/463"
tracker_status: backlog
---

# The outside-merge audit can pass a merge over a failed legacy commit status

## Description

With neither `min_checks` nor `required_checks` set, the poller never reads commit statuses for a merge waiting for its audit, and the audit reads the missing statuses as none. A merge made outside the gate over a failed legacy status is recorded as passed.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Run the scheduled polls against a mocked API: the check runs passed before the merge, and a legacy status failed before it.
2. Merge outside the gate, with no `min_checks` and no `required_checks`.

Actual: the audit records `passed`.

Expected: `checks_failed`. With `min_checks=1` the same fixture gives `checks_failed`.

Reproduced on main `9a98895` end to end (the report's CI workflow precondition is not needed).

## Cause Hypothesis

A change for the trial fixes (dd247a3) reads statuses for waiting merges only when a minimum or required names are set, and the audit waits for an unread status read only when a minimum is set. The docs make no such exception.

## Acceptance Criteria

1. **A failed status is found**
   **Given** a project with `controller_merges = false` and an outside merge over a legacy status that failed before the merge, with no minimum or required names
   **When** the merge is audited
   **Then** the outcome is `checks_failed`
2. **Unread statuses are not read as none**
   **Given** a merge whose statuses have not been read since it merged
   **When** the audit runs
   **Then** it waits, and records `unreadable` only if the statuses stay unread for an hour, rather than passing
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The outside-merge audit can pass a PR with a failed legacy commit status"
- Outside-merge audit — docs/features.md, "Merges made outside the gate"
- Related — https://github.com/mgd43b/plotroom/issues/362

## Notes

- Assumption: the code changes to match the docs (every check and status at the merge counts without `required_checks`). The cost is one status read per merge waiting for its audit.
- Code locations, for the builder: `_status_heads` in `src/plotroom/adapters/github/details.py`; the status wait in `src/plotroom/core/outside_merge.py`. An existing audit test passes no statuses with the default policy and changes with the fix.
- Backlog 75 is built after this one: it reads statuses for the same waiting merges.
- Assumption: the report's CI workflow precondition is not needed; the reproduction holds without it.
- Risk: medium, because a wrong audit passes or flags outside merges, and adds reads.
