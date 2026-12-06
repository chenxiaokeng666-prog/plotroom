---
id: 48
type: story
title: "A read-only observer role can read the board and act on nothing"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "426"
remote: "https://github.com/mgd43b/plotroom/issues/426"
tracker_status: done
---

# A read-only observer role can read the board and act on nothing

## Description

Every token role can change something. The simple token roles are `orchestrator`, `clerk`, `drain` and `bridge` (`src/plotroom/core/roles.py`). A clerk token also acknowledges clerk items, and once a clerk exists, `merge_ready` items move to that role. So a second session that should only watch must hold a role that acts, and issuing it changes where items go.

Asked for in a trial on a private consumer repository on 2026-12-06 on 0.5.2: the consumer wants a second observer session that can read and cannot act.

## Acceptance Criteria

1. **An observer reads**
   **Given** a token with an observer role
   **When** it calls the read tools (the board, lanes, items, search, CI reads)
   **Then** they answer as they do for the orchestrator
2. **An observer acts on nothing**
   **Given** a token with an observer role
   **When** it calls any tool that writes, acknowledges, claims or sends
   **Then** the call is refused, and the refusal names the role
3. **An observer moves no items**
   **Given** a project with an observer token and no clerk
   **When** items are raised
   **Then** they go to the same roles as without the observer
4. **Tests and docs**
   **Given** the test suite and the setup docs
   **When** a reader looks up how to give a session read-only access
   **Then** tests that fail before the change cover 1 to 3, and the docs describe the role and how to issue it

## References

- src/plotroom/core/roles.py
- src/plotroom/adapters/mcp/server.py
- related: #375, #348
- asked for in a trial on 0.5.2, 2026-12-06

## Notes

- Decision: 2026-12-06, filed on mgd43b's go-ahead: "File all five".
- Verification scope, 2026-12-06: `test_the_observer_reads_without_acting_or_routing` covered criterion 3 because the trial project had a clerk. The trial verified the permitted reads and refused writes. [Closing comment](https://github.com/mgd43b/plotroom/issues/426#issuecomment-7452304914)
