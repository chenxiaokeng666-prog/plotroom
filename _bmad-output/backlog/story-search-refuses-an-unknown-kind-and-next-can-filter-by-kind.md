---
id: 40
type: story
title: "search refuses an unknown kind, and next can filter by kind"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
tracker_id: "413"
remote: "https://github.com/mgd43b/plotroom/issues/413"
tracker_status: backlog
---

# search refuses an unknown kind, and next can filter by kind

## Description

`Ledger.search` (`src/plotroom/core/ledger.py`) intersects the asked kinds with the visible ones, so a kind it does not know, such as `flake_candidate` instead of `core.flake_candidate`, returns an empty page instead of an error. A consumer's orchestrator took the empty page as "no flake candidates". `search` also covers events, not open items, and `next` has no kind filter, so 31 open flake items had to be paged one by one.

Asked by a consumer's orchestrator in a trial on 0.4.4, 2026-12-05.

## Acceptance Criteria

1. **An unknown kind is refused**
   **Given** a `search` call whose kinds include one that is not a search kind
   **When** it is called
   **Then** it is refused, and the error lists the valid kinds for the caller's role
2. **Known kinds work as today**
   **Given** a `search` call with valid kinds
   **When** it is called
   **Then** results are as today
3. **next filters by kind**
   **Given** open items of several kinds
   **When** `next` is called with a kind
   **Then** only items of that kind are returned, and an unknown kind is refused with the valid list
4. **Tests and docs**
   **Given** the test suite and the tool docs
   **When** a reader looks up `search` and `next`
   **Then** tests that fail before the change cover 1 to 3, and the docs say what kinds exist and that `search` covers events, not open items

## References

- src/plotroom/core/ledger.py
- src/plotroom/adapters/mcp/server.py
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
