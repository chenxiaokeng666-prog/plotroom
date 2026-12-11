---
id: 59
type: bug
title: "The outside-merge audit can miss a check that was red at merge time"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "454"
remote: "https://github.com/mgd43b/plotroom/issues/454"
tracker_status: backlog
---

# The outside-merge audit can miss a check that was red at merge time

## Description

GitHub can report a failed check run and later update the same run to success. Plotroom keeps the earlier failure, but the outside-merge audit reads only the current check rows. A merge made outside the gate while the check was red can pass the audit.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Read check run 3 failed, completed 60 seconds before the merge.
2. Read the same run again, now successful and started 10 seconds after the merge.
3. Audit the outside merge.

Actual: `passed` with no required names or minimum, and `checks_unfinished` when the check is required.

Expected: `checks_failed`.

Reproduced on main `9a98895` with two real check reads and the audit: the kept failure is present but unused.

## Cause Hypothesis

The audit walks only the current check rows and ignores kept failures; it also orders runs by ID, which cannot separate two observations of one ID.

## Acceptance Criteria

1. **A failure at the merge is found**
   **Given** a project with `controller_merges = false` and a check whose latest run completed by the merge failed, and whose run was later updated
   **When** the outside merge is audited
   **Then** the outcome is `checks_failed`, with or without required names
2. **A failure fixed before the merge still passes**
   **Given** a check that failed and was re-run to success before the merge, in a project with `controller_merges = false`
   **When** the outside merge is audited
   **Then** that check counts as passed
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
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The outside-merge audit can miss a check failure that existed at merge time"
- Outside-merge audit — docs/features.md, "Merges made outside the gate"
- Related — https://github.com/mgd43b/plotroom/issues/362
- Related — https://github.com/mgd43b/plotroom/issues/381

## Notes

- Code locations, for the builder: `review_merge` and `_bucket_at_merge` in `src/plotroom/core/outside_merge.py`; kept failures in `src/plotroom/adapters/github/ci.py`.
- Risk: medium, because a wrong audit passes or flags outside merges.
