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
---

# lane_ready refusal hides that the projection is behind

## Description

For about 45 seconds after a push, `lane_ready` refuses the new head with "the PR and head must match the open GitHub projection", until the GitHub projection catches up. The message reads as if the PR or head were wrong. It should say the projection hasn't seen that head yet and when to retry.

## Reproduction

1. In a trial of 0.1.2 on a private repository, push a new head to a lane's open PR.
2. Call `lane_ready` with that PR and head right away.
3. It is refused with the message above for about 45 seconds, then accepted.

Expected: the refusal says the projection is behind the pushed head, with its as-of time.

## Cause Hypothesis

`lane_ready` compares the given head with the projection's open PR row, and the refusal does not distinguish a wrong head from one the projection has not polled yet.

## Acceptance Criteria

1. **The refusal says the projection is behind**
   **Given** a head the projection has not polled yet
   **When** `lane_ready` is called with it
   **Then** the refusal says the projection has not seen that head, with the projection's as-of time, and a wrong PR or head still gets the existing message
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
