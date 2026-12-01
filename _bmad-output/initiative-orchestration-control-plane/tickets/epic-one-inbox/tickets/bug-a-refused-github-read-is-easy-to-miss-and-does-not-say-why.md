---
id: 20
type: bug
title: "A refused GitHub read is easy to miss and does not say why"
parent: epic-one-inbox
covers: [R1, R2]
after: [2]
refined: false
hitl: false
risk: medium
tracker_id: "271"
remote: "https://github.com/mgd43b/plotroom/issues/271"
tracker_status: backlog
---

# A refused GitHub read is easy to miss and does not say why

## Description

When GitHub refuses a resource (for example check runs, which a fine-grained PAT cannot read on a private repository), the poller logs one warning per head without the HTTP status, marks the resource incomplete, and the snapshot still reports GitHub as available; every merge_gate then answers checks_unreadable. The GitHub App path also requests no commit-status permission although the gate reads statuses. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: With a fixture GitHub that answers 403 for check runs, the daemon logs the endpoint, status and resource once per resource, snapshot() names the unreadable resource and the reason, and merge_gate's reason says the credential cannot read it; the App credential requests every permission the gate reads, commit statuses included.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
