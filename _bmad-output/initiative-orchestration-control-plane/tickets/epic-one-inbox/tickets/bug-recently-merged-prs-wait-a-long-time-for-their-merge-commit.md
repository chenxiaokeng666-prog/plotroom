---
id: 21
type: bug
title: "Recently merged PRs wait a long time for their merge commit"
parent: epic-one-inbox
covers: [R1]
after: [2]
refined: false
hitl: false
risk: low
tracker_id: "272"
remote: "https://github.com/mgd43b/plotroom/issues/272"
tracker_status: backlog
---

# Recently merged PRs wait a long time for their merge commit

## Description

The merge-commit backfill takes up to two PRs per detail pass, oldest first, and a PR whose read fails is retried forever with no end state, so on a repository with many merged PRs the newest can show merged with no merge commit for hours. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: With a fixture of many merged PRs missing merge commits, the newest is filled within one detail pass, a PR whose read keeps failing reaches a recorded end state after a bounded number of attempts, and the rest still drain.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
