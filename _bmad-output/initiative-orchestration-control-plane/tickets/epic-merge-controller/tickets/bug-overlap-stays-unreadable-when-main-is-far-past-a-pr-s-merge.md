---
id: 21
type: bug
title: "Overlap stays unreadable when main is far past a PR's merge base"
parent: epic-merge-controller
covers: [R3]
after: [13]
refined: false
hitl: false
risk: high
tracker_id: "275"
remote: "https://github.com/mgd43b/plotroom/issues/275"
tracker_status: backlog
---

# Overlap stays unreadable when main is far past a PR's merge base

## Description

The pull comparison gives up when either side of the comparison has 300 or more files (GitHub's compare cap) or is not 'ahead', and when the PR or main moves during the read; after the first failure nothing is written or logged, so the resource's as_of freezes and merge_gate stays at overlap_unreadable for an old PR. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: With a fixture where main is more than 300 changed files past the merge base, merge_gate reaches an overlap verdict (or refuses with a reason naming the cap), the failure is logged with its cause, and a comparison interrupted by a moving head is retried and completes.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
