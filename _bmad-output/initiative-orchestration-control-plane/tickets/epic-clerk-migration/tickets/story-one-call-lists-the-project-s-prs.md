---
id: 10
type: story
title: "One call lists the project's PRs"
parent: epic-clerk-migration
covers: [R4]
after: [9]
hitl: false
risk: low
tracker_id: "280"
remote: "https://github.com/mgd43b/plotroom/issues/280"
tracker_status: backlog
---

# One call lists the project's PRs

## Description

Per R4, a prs tool returns the project's PRs, paged within the token budget, with number, title, head SHA and branch, state, draft, merge state, labels, merge time, merge commit, merger, auto-merge and owning lane.

## Requirements

Verify: On a fixture repository, prs returns every listed field for open and merged PRs, pages within the budget, filters by state, and shows the owning lane from the lane table.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/290
