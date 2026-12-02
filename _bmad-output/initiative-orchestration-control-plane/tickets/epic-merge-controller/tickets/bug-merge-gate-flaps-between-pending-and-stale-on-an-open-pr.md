---
id: 27
type: bug
title: "merge_gate flaps between pending and stale on an open PR"
parent: epic-merge-controller
covers: [R1, R3]
after: [13, 2.24]
assignee: ""
refined: false
hitl: false
risk: high
severity: P1
tracker_id: "315"
remote: "https://github.com/mgd43b/plotroom/issues/315"
tracker_status: done
---

# merge_gate flaps between pending and stale on an open PR

## Description

On a busy repository, `merge_gate` for an open PR with CI running alternates between `checks_pending` and `pr_stale` or `checks_stale` about once a minute and never settles, so the gate never gives a final verdict and can't be relied on to merge. No trial on any version has seen a MERGE verdict.

## Reproduction

1. A trial of 0.2.0 on a private repository with about 770 merged PRs and several open ones, default `poll_seconds` (60).
2. One open PR with CI running: `merge_gate` tracked the checks correctly (`checks_pending` 10, then 7, 4, 2), but about every minute the answer switched to `pr_stale` or `checks_stale` and back, for nine minutes.
3. The merge-record backfill was running at the same time (about three older PRs filled per minute).

Expected: a steady `checks_pending` that updates as checks finish, then a final verdict.

## Cause Hypothesis

`merge_gate` holds the PR poll cursor and each detail resource (checks, statuses, threads, main) to `max_age` (two minutes, twice the default poll); the PR row itself is held to `pull_max_age` (62 minutes by default) when a cursor exists, so a two-minute-old row alone does not make it `pr_stale`. The detail pass refreshes a capped, rotating set of open PRs per poll, oldest first, and the merge-record backfill shares the same poll's time and request budget. So a PR's detail resources can age past the window between detail-pass visits, and a poll that overruns can let the cursor age past it. Unconfirmed; a larger `poll_seconds` was not tried.

## Acceptance Criteria

1. **The verdict stays current while polling keeps up**
   **Given** an open PR with CI running on a repository with many open PRs while the merge-record backfill runs
   **When** `merge_gate` is called repeatedly for that PR
   **Then** it never answers `pr_stale` or `checks_stale` while polling keeps up, tracks pending checks as they finish, and gives the final verdict when CI ends
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md
- live MERGE check — https://github.com/mgd43b/plotroom/issues/278

## Notes

- Decision: 2026-12-01, from the 0.2.0 trial on a private repository, filed for mgd43b's go-ahead.
- Built: https://github.com/mgd43b/plotroom/pull/319
- Reopened: 2026-12-02, the 0.2.1 trial on a busy private repository still flapped (278 s cycle against a 120 s window).
- Built (reopened): https://github.com/mgd43b/plotroom/pull/325
