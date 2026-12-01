---
id: 22
type: bug
title: "The first poll of a busy repository floods the board and shows no progress"
parent: epic-one-inbox
covers: [R1]
after: [2]
refined: false
hitl: false
risk: medium
tracker_id: "273"
remote: "https://github.com/mgd43b/plotroom/issues/273"
tracker_status: backlog
---

# The first poll of a busy repository floods the board and shows no progress

## Description

The first full PR walk commits only when it ends, so merge_gate says pr_stale for minutes and its as_of stays at the first poll while snapshot().github.as_of moves; the backfill then emits thousands of events, so wait() and plotroom watch wake constantly, and nothing says how far the backfill has got. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: On a fixture repository with hundreds of PRs, snapshot() shows backfill progress until it ends, a waiting client wakes a bounded number of times during the backfill, and merge_gate's as_of and snapshot()'s GitHub as_of are each labeled with what they measure.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
