---
id: 3
type: bug
title: "lane_ready refusal hides that the projection is behind"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "308"
remote: "https://github.com/mgd43b/plotroom/issues/308"
tracker_status: backlog
---

# lane_ready refusal hides that the projection is behind

## Description

For about 45 seconds after a push, `lane_ready` refuses the new head with "the PR and head must match the open GitHub projection", until the GitHub projection catches up. The message reads as if the PR or head were wrong. It should say what the projection last saw for that PR and when, so the caller can tell a stale projection from a wrong head.

## Reproduction

1. In a trial of 0.1.2 on a private repository, push a new head to a lane's open PR.
2. Call `lane_ready` with that PR and head right away.
3. It is refused with the message above for about 45 seconds, then accepted.

Expected: the refusal names the head the projection holds for that PR and the projection's as-of time.

## Cause Hypothesis

`lane_ready` compares the given head with the projection's open PR row, and the refusal does not distinguish a wrong head from one the projection has not polled yet.

## Acceptance Criteria

1. **The refusal says the projection is behind**
   **Given** a head the projection has not polled yet
   **When** `lane_ready` is called with it
   **Then** the refusal says the projected head for that PR differs from the given head, names the projected head and the projection's as-of time, and claims the projection is behind only when a fresh read of the PR from GitHub confirms the given head; when that read is unavailable it asserts no reason
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — none (post-merge checklists, epic 6, which is closed)
- lane_ready — docs/features.md, Post-merge checklists

## Notes

- Decision: 2026-12-01, the 0.1.2 trial findings, filed for mgd43b's go-ahead.
- Built: https://github.com/mgd43b/plotroom/pull/309
