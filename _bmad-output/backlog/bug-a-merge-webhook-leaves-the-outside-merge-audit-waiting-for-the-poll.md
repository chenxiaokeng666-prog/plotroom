---
id: 75
type: bug
title: "A merge webhook leaves the outside-merge audit waiting for the scheduled poll"
parent: none
covers: []
after: [68]
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "470"
remote: "https://github.com/mgd43b/plotroom/issues/470"
tracker_status: backlog
---

# A merge webhook leaves the outside-merge audit waiting for the scheduled poll

## Description

The scheduled poll reads commit statuses for merged PRs waiting for an outside-merge audit. The targeted read that a merge webhook triggers reads statuses only for open PRs, so the audit waits for the next scheduled cycle although the webhook already refreshed the PR and its checks.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Run the daemon against a mocked API, with `min_checks = 1` (until backlog 68 lands, the scheduled poll reads statuses for waiting merges only with a minimum or required names), and trigger the targeted read on a PR that just merged and waits for its audit.

Actual: the mock sees a check-run read and no status read; the review stays pending until the next scheduled cycle.

Expected: the targeted read reads the statuses and the audit is recorded.

Reproduced on main `9a98895` in an adapter test.

## Cause Hypothesis

The targeted read decides to read statuses from the PR being open; the scheduled pass decides from the list of heads that need statuses, which includes waiting merges.

## Acceptance Criteria

1. **A merge webhook completes the audit**
   **Given** a project with `controller_merges = false` and a just-merged PR waiting for its audit
   **When** the webhook's targeted read runs
   **Then** its statuses are read and the audit is recorded without waiting for the scheduled poll
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 2

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A merge webhook leaves the outside-merge audit waiting for the scheduled poll"
- Webhook refresh — docs/features.md, "Wake polling from GitHub webhooks"
- Related — https://github.com/mgd43b/plotroom/issues/439

## Notes

- Code locations, for the builder: `_forced_pull` in `src/plotroom/adapters/github/details.py`. Built after 68, which changes which heads need statuses.
- Risk: low, because one targeted read.
