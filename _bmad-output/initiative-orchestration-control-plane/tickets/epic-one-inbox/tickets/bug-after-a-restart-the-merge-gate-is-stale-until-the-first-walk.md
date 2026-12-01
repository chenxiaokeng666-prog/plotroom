---
id: 24
type: bug
title: "After a restart the merge gate is stale until the first walk, and old merge facts fill slowly"
parent: epic-one-inbox
covers: [R1]
after: [22]
refined: false
hitl: false
risk: low
tracker_id: "307"
remote: "https://github.com/mgd43b/plotroom/issues/307"
tracker_status: backlog
---

# After a restart the merge gate is stale until the first walk, and old merge facts fill slowly

## Description

After a daemon restart, merge_gate answers pr_stale and checks_stale for open PRs until the first full walk finishes, and the merge-fact backfill for older merged PRs barely moves (after 35 minutes, 12 of 760 merged PRs had a merger and 34 a merge commit). Recent merges fill live, so only history is affected. Found in a trial of 0.1.2 on a private repository (2026-12-01).

## Requirements

Verify: On a fixture repository with hundreds of merged PRs, a restart gives open PRs a non-stale verdict within one poll interval, and the backfill fills the merger and merge commit of older PRs at a documented, bounded rate that finishes.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/309
