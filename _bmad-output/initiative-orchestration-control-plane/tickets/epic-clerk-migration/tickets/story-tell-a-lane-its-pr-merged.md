---
id: 12
type: story
title: "Tell a lane its PR merged"
parent: epic-clerk-migration
covers: [R6]
after: [3.6, 3.7, 9]
hitl: false
risk: medium
tracker_id: "282"
remote: "https://github.com/mgd43b/plotroom/issues/282"
tracker_status: backlog
---

# Tell a lane its PR merged

## Description

Per R6, when a lane's PR merges its worker is told once through its configured channel (switchboard send for Codex, the outbox and drain for Claude), and the documentation shows how to configure both routes.

## Requirements

Verify: For a fixture merge of a Codex lane's PR and a Claude lane's PR, each worker receives one message with the PR and merge commit, a restart sends no duplicate, and a lane with no route opens an item for the orchestrator.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/290
