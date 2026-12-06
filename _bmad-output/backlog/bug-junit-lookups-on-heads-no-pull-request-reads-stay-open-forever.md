---
id: 43
type: bug
title: "JUnit lookups on heads no pull request reads again stay open forever"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "419"
remote: "https://github.com/mgd43b/plotroom/issues/419"
tracker_status: done
---

# JUnit lookups on heads no pull request reads again stay open forever

## Description

A check's JUnit lookup is read again only when a PR's detail read covers that check's head. The poller picks PRs: open PRs (`ACTIVE_DETAIL_TARGETS`), newly closed or merged PRs (`TERMINAL_DETAIL_TARGETS`) and merged PRs held for a JUnit read (`HELD_JUNIT_TARGETS`, added in 0.5.1 by #417), all in `src/plotroom/adapters/store_sqlite/github_sql.py`. Two kinds of head are never picked again:

- a head no tracked PR points at any more, for example an earlier head of a PR that later moved, or a head seen only through main;
- the head of a closed PR whose detail read is already marked done.

So checks on those heads keep `deferred`, `retry_deferred` or `unavailable` for good. They count as open work, take part in nothing, and never reach a final state.

Seen live on 0.5.0 in a trial on a private consumer repository on 2026-12-05. After 33 polls, 161 of the 363 open lookups had not been read since before the 0.5.0 start: 141 on 21 heads that no tracked PR points at, and 20 on 5 closed PRs already marked done. 0.5.1 (#417) re-reads only held merged PRs, so it does not reach them.

## Acceptance Criteria

1. **A lookup on an unread head ends**
   **Given** a check with an open JUnit lookup on a head that no PR selection will read again
   **When** the daemon polls
   **Then** within a bounded number of polls the check either is read once more and settles, or gets a final state with a cause that says its head is no longer read, and it no longer counts as open
2. **A closed PR's head is not dropped silently**
   **Given** a closed or merged PR already marked done while its head still has open JUnit lookups
   **When** the daemon polls
   **Then** those lookups are read once more or given the final state from 1. The PR's own mark does not hide them
3. **Heads that are read still behave as today**
   **Given** a check on the head of an open PR or of a held merged PR
   **When** the daemon polls
   **Then** its lookups follow today's rules, and this change adds no reads for them
4. **Cost stays bounded**
   **Given** many such heads, for example 21 heads with 141 checks and 5 closed PRs with 20 checks
   **When** the daemon polls
   **Then** the GitHub requests this adds per poll are bounded, and the docs state the bound
5. **Tests and docs**
   **Given** the test suite and the docs that describe JUnit evidence
   **When** a reader looks up when an open lookup ends
   **Then** tests that fail before the fix cover 1 to 4, and the docs describe the case

## References

- src/plotroom/adapters/store_sqlite/github_sql.py
- src/plotroom/adapters/github/details.py
- src/plotroom/adapters/github/ci.py
- docs/features.md
- related: #393, #397, #414, #417
- found in a trial on 0.5.0, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "Yes, file it".
- Verification scope, 2026-12-06: The trial visited only unread heads. Heads still read by a PR had no open lookup at upgrade, and the trial did not exercise the held-merged path. Requests stayed within the documented bound, with too few samples to compare versions. [Closing comment](https://github.com/mgd43b/plotroom/issues/419#issuecomment-7448784262)
