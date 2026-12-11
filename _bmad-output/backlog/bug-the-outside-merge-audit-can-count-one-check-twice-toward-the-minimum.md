---
id: 60
type: bug
title: "The outside-merge audit can count one check twice toward the minimum"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "455"
remote: "https://github.com/mgd43b/plotroom/issues/455"
tracker_status: backlog
---

# The outside-merge audit can count one check twice toward the minimum

## Description

A check run named `Test` and a legacy commit status named `test` are one check to the live gate, which compares names without case. The outside-merge audit counts them as two, so it can pass a merge that had fewer checks than `min_checks`.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Supply one passing check run `Test` and one passing status `test`, with `min_checks=2`, to the live gate and to the outside-merge audit.

Actual: the gate counts one check and refuses with `checks_below_minimum`; the audit passes.

Expected: the audit counts one check as the gate does.

Reproduced on main `9a98895` in a unit test.

## Cause Hypothesis

The audit merges status contexts into its checks by exact name and counts every entry; the gate drops a status whose name matches a check name, ignoring case.

## Acceptance Criteria

1. **The audit counts like the gate**
   **Given** a project with `controller_merges = false` and a check run and a status whose names differ only in case
   **When** an outside merge with a minimum is audited
   **Then** they count as one check, and the merge is not passed below the minimum
2. **Different checks still count apart**
   **Given** a check run and a status whose names differ by more than case
   **When** an outside merge with a minimum is audited
   **Then** they count as two checks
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The outside-merge audit can count one check twice toward the configured minimum"
- Outside-merge audit — docs/features.md, "Merges made outside the gate"
- Related — https://github.com/mgd43b/plotroom/issues/362

## Notes

- Code locations, for the builder: the count in `src/plotroom/core/outside_merge.py`; the gate's count in `src/plotroom/core/merge_gate.py`.
- Risk: low, because a wrong count only shifts the minimum's edge.
