---
id: 23
type: story
title: "Name the GitHub credential by a secret-manager reference"
parent: epic-one-inbox
covers: [R12]
after: [2, 6]
hitl: true
risk: medium
tracker_id: "274"
remote: "https://github.com/mgd43b/plotroom/issues/274"
tracker_status: backlog
---

# Name the GitHub credential by a secret-manager reference

## Description

Per R12, a project's GitHub credential can be given as a secret-manager reference (a 1Password op:// URI first), resolved by the daemon, so neither the environment nor a plain file holds the token and serve needs no password-manager wrapper. The setup and the resolver's own approval prompt are confirmed with a person's password manager.

## Requirements

Verify: With a fixture resolver, a project configured with a reference polls GitHub with the resolved token, a credential scan finds the token in no record or log, and a failed resolution leaves the project unready with a clear reason; a person confirms the 1Password path starts serve with one approval.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/290
