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
- Witness fix: the integrated epic 2 witness failed on main after #290 (run 46587879282) for a reason outside #290. Another lane's branch-update acceptance opened a disposable pull request (number 8) in the shared fixture repository on 2026-11-30, and the archived witness pinned the whole pull request listing to fixture pull requests 1, 2, 4 and 5. The witness now shows the daemon only the pinned pull requests. It also checks the archived merged pull request's merge time always, and its merger and auto-merge fields while the daemon's 14-day merger backfill window is open (the archived pull request ages out of it, so a later run expects no read), so #279 has a live witness for a by-hand merge only; an auto-merge fixture merge is still unwitnessed. A failure in the credential-backed step now names its file and line. PR: https://github.com/mgd43b/plotroom/pull/291
