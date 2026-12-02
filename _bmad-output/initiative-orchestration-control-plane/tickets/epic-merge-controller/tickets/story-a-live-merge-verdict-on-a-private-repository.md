---
id: 24
type: story
title: "A live MERGE verdict on a private repository"
parent: epic-merge-controller
covers: [R1, R2, R3]
after: [21, 22, 23, 2.20, 27]
hitl: true
risk: medium
tracker_id: "278"
remote: "https://github.com/mgd43b/plotroom/issues/278"
tracker_status: backlog
---

# A live MERGE verdict on a private repository

## Description

The trial never saw a MERGE verdict: its only open PR failed the comparison. A person points a daemon with a classic repo-scope token at a private test repository with one healthy open PR and confirms merge_gate walks every rule to MERGE, then makes the PR unhealthy one rule at a time.

## Requirements

Verify: On a private test repository, merge_gate returns MERGE for a healthy open PR, and each rule's refusal appears when that rule alone is broken; the evidence is recorded in the epic's Notes.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md
