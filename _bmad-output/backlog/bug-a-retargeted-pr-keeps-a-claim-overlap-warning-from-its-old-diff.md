---
id: 63
type: bug
title: "A retargeted PR keeps a claim-overlap warning from its old diff"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "458"
remote: "https://github.com/mgd43b/plotroom/issues/458"
tracker_status: backlog
---

# A retargeted PR keeps a claim-overlap warning from its old diff

## Description

Retargeting a PR can replace its diff while keeping its head. Overlap reconciliation accepts a cached file list whose head matches, even when the PR has changed since that list was read, and a same-head update does not trigger reconciliation at all. The board can keep a conflict from the old diff while the new file list is unread.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Seed an unrelated PR touching a claimed path and confirm its overlap.
2. Commit a new pull-list observation with the same head and a later `updated_at`, as a retarget produces.

Actual: the cached file list keeps its old timestamp and the board keeps the conflict.

Expected: the board does not present the old diff's overlap as confirmed once the PR has changed.

Reproduced on main `9a98895` in two ledger tests, one with a forced reconcile and one without; both keep the overlap (`[1] == []`).

## Cause Hypothesis

Two causes. The overlap lookup checks only the head of the cached file list, while the confirmed-file lookup beside it also checks the pull's version and update time. And a same-head pull update is saved without marking overlaps changed.

## Acceptance Criteria

1. **A changed PR's old diff is not a confirmed overlap**
   **Given** a PR whose update time moves after its file list was read
   **When** the board reconciles overlaps
   **Then** the old file list's overlap is not shown as confirmed; once the new file list is read, the overlap reflects it
2. **A comment does not close a real overlap**
   **Given** a PR whose files still overlap a claim and that only gets a comment
   **When** polls run
   **Then** its overlap item stays open
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## Boundaries

- A comment, which also moves `updated_at`, does not close a real overlap.

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A retargeted PR can keep a claim-overlap warning from its old diff"
- Claims and overlaps — docs/tools.md, `claims` and `overlaps`

## Notes

- Code locations, for the builder: `_confirmed_files` and `confirmed_paths` in `src/plotroom/core/pull_overlaps.py`; the same-head save in `src/plotroom/core/github.py`; `apply_resource` in the GitHub projection. The head-only file fixtures in `tests/test_claims.py` will need the pull version.
- Risk: medium, because a wrong reconcile can hide a real conflict.
