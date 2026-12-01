---
id: 26
type: bug
title: "Merge gate refuses Release Please PRs, which Kody never reviews"
parent: epic-merge-controller
covers: []
after: [25]
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "299"
remote: "https://github.com/mgd43b/plotroom/issues/299"
tracker_status: backlog
---

# Merge gate refuses Release Please PRs, which Kody never reviews

## Description

Release Please opens its release PR through GitHub Actions, and Kody posts no review on it, so the required Merge gate check (#286), which needs a Kody review on some commit of the PR, cannot pass. Release PRs then need the owner's ruleset bypass to merge. A release PR that only bumps the version and adds the changelog should be able to merge through the normal ruleset.

## Reproduction

1. Release PR #295 (0.1.2) was opened by Release Please through GitHub Actions on 2026-12-01.
2. None of its commits got a "Kody Code Review" check run, and Kody did not respond to an `@kody start-review` comment within ten minutes.
3. Merge gate could not pass, and mgd43b merged #295 with the ruleset bypass.

Expected: the release PR merges through the ruleset without a bypass, while every other PR still needs a Kody review.

## Cause Hypothesis

Kody skips PRs authored by the GitHub Actions app, and Merge gate has no rule for a PR whose whole diff is a Release Please version bump and changelog.

## Acceptance Criteria

1. **A release PR can merge through the ruleset**
   **Given** a Release Please PR that changes only the version files and `CHANGELOG.md`
   **When** its CI passes
   **Then** Merge gate passes without a Kody review, and a PR with any other change still needs a Kody review on one of its commits
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or Kody can be made to review such PRs, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md
- Merge gate — docs/auto-merge.md
- release PR — https://github.com/mgd43b/plotroom/pull/295

## Notes

- Decision: 2026-12-01, mgd43b: "Yes, file them" (the three release-process fixes found while releasing 0.1.2).
- Built: https://github.com/mgd43b/plotroom/pull/303
