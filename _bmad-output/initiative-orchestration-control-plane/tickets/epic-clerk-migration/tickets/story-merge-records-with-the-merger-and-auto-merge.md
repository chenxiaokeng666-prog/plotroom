---
id: 9
type: story
title: "Merge records with the merger and auto-merge"
parent: epic-clerk-migration
covers: [R3]
after: [2.21]
hitl: false
risk: low
tracker_id: "279"
remote: "https://github.com/mgd43b/plotroom/issues/279"
tracker_status: backlog
---

# Merge records with the merger and auto-merge

## Description

Per R3, each observed merge records its merge commit, merge time, the merger's login and whether GitHub auto-merge was armed, by whom and when, read within one poll of the merge.

## Requirements

Verify: For fixture merges by hand and by auto-merge, each record shows the merge commit, time, merger and auto-merge fields within one poll, and a merge whose fields GitHub returns late is completed on a later poll.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/290
