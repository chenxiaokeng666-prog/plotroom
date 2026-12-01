---
id: 11
type: story
title: "A red main reports its failing jobs with log excerpts"
parent: epic-clerk-migration
covers: [R5]
after: [4.2]
hitl: false
risk: medium
tracker_id: "281"
remote: "https://github.com/mgd43b/plotroom/issues/281"
tracker_status: backlog
---

# A red main reports its failing jobs with log excerpts

## Description

Per R5, when main's latest completed CI run goes red, the orchestrator gets one item naming the run, the failing jobs and tests and a short log excerpt for each failing test; the full job logs are kept where the orchestrator can read them.

## Requirements

Verify: A fixture red run on main opens one item with the run, jobs, tests and a three-line excerpt each, the full logs can be read through the server, and a second poll of the same run opens nothing new.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/290
