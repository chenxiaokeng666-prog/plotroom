---
id: 42
type: bug
title: "JUnit lookups on completed attempts drain about one check a poll, so merged pull requests leave the queue unread"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "414"
remote: "https://github.com/mgd43b/plotroom/issues/414"
tracker_status: done
---

# JUnit lookups on completed attempts drain about one check a poll, so merged pull requests leave the queue unread

## Description

0.4.4 bounds each JUnit read and keeps a check's verified job across polls (#403, Refs #393), and it ends a completed attempt with no report at `no_report` (#399, Refs #397). Both work, but in a trial they drain almost nothing:

- In `src/plotroom/adapters/github/ci.py`, every JUnit lookup in a poll shares one budget of 8 lookups and 8 s (`seconds_left`, `attempts_left`).
- A lookup on a check of a later attempt first lists that attempt's jobs, which took 3.4 to 4.7 s live. So about one or two such lookups fit per poll.
- A lookup the budget cuts off before it attributes the job keeps nothing, goes to `retry_deferred` and logs nothing.
- A completed attempt's job list never changes, but `JUnitReader` caches it only for one poll.
- Meanwhile `_held_merged_mark` in `src/plotroom/adapters/github/details.py` holds a merged PR in the poll for at most `MAX_JUNIT_WAITS` (30) passes while a JUnit read of its head is open, then marks it read for good. The checks it still waits for are never read.

Seen live on 0.4.4 in a trial on a private consumer repository on 2026-12-05, polling every 300 s:
- About 20 checks became final in 16 polls, against about 600 pending.
- 31 merged heads that were re-read held 225 pending checks. All 225 have no report artifact; 221 are on a completed attempt and 218 are jobs of a later attempt, so all should end at `no_report`. Only 2 reached it in about 90 minutes.
- None of the pending checks holds a stored verified job (`junit_job`). `junit_deferred_polls` has a median of 24 and a max of 48.
- 60 of the 69 held merged PRs are at pass 7 of 30.
- The 225 checks come from only 31 runs, and only 3 of those runs hold any unexpired report artifact.

So a failed-then-passed test on a re-run is never seen at test level, which is what #393 and #397 set out to fix.

## Acceptance Criteria

1. **A completed attempt's job list is read once**
   **Given** several checks whose jobs belong to the same completed run attempt
   **When** their JUnit is looked up, in the same poll or in later polls
   **Then** the attempt's job list is read from GitHub at most once while it is kept, and every one of those checks is attributed from it
2. **A lookup cut off by the budget keeps its progress**
   **Given** a lookup the poll's budget cuts off after it read the attempt's job list or attributed the job
   **When** the next poll looks the check up again
   **Then** it starts from what was already read (the job list, the attributed job), not from the beginning
3. **The backlog drains**
   **Given** 600 pending checks on completed attempts spread over 31 runs, with no report artifacts, at a 300 s poll and GitHub reads of the latencies seen live
   **When** the daemon polls
   **Then** every one of them reaches a final state well before its merged PR runs out of passes. State the expected polls in the PR, and keep the number of GitHub requests per poll bounded
4. **A merged PR does not leave the queue unread**
   **Given** a merged PR whose head still has checks with open JUnit reads
   **When** it reaches its last pass
   **Then** either those checks are read first, or each one is given a final state with a cause that says it was not read, and the PR logs once that it left the queue with checks unread
5. **A cut-off is visible**
   **Given** a lookup cut off by the poll's budget
   **When** the poll ends
   **Then** the poll's summary or the log counts cut-off lookups, without one line per check per poll
6. **Tests and docs**
   **Given** the test suite and the docs that describe JUnit evidence
   **When** a reader looks up how lookups are budgeted
   **Then** tests that fail before the fix cover 1 to 5, and the docs describe the budget, what is kept across polls and the merged-PR pass limit

## References

- src/plotroom/adapters/github/ci.py
- src/plotroom/adapters/github/junit.py
- src/plotroom/adapters/github/details.py
- docs/features.md
- related: #393, #397, #399, #403
- found in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "Yes, file it".
- Verification scope, 2026-12-05: The held backlog drained within two held passes, and requests per poll stayed bounded. The cause of the higher request count compared with 0.5.0 remains unknown. [Closing comment](https://github.com/mgd43b/plotroom/issues/414#issuecomment-7447524873)
- The [follow-up held-pass plan](plan-history/bug-junit-lookups-on-completed-attempts-drain-about-one-check-a-poll-held-plan.md) records the second build under this ticket.
