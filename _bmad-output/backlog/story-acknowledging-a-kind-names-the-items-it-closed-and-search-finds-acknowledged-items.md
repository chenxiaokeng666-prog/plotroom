---
id: 46
type: story
title: "Acknowledging a kind names the items it closed, and search finds acknowledged items"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
tracker_id: "424"
remote: "https://github.com/mgd43b/plotroom/issues/424"
tracker_status: backlog
---

# Acknowledging a kind names the items it closed, and search finds acknowledged items

## Description

`ack_kind` (`src/plotroom/core/next_items.py`) acknowledges every open item of one kind and returns only `{"kind", "acknowledged": count}`. No tool lists acknowledged items by kind or by time, so a caller cannot tell which items one call closed. The ledger keeps them, with `closed_seq`.

Seen in a trial on a private consumer repository on 2026-12-06 on 0.5.2. One `ack_kind` call cleared 43 flake candidates, 14 of which had not been exported yet. The trial recovered all 43 only by reading the ledger by `closed_seq`.

## Acceptance Criteria

1. **ack_kind names what it closed**
   **Given** open items of one kind
   **When** `ack_kind` acknowledges them
   **Then** the result lists the ids of the items it closed, as well as the count
2. **Search finds acknowledged items**
   **Given** acknowledged items of several kinds closed at different times
   **When** search is asked for acknowledged items of one kind in a time range
   **Then** it returns exactly those items
3. **Tests and docs**
   **Given** the test suite and the tool docs
   **When** a reader looks up how to find what an acknowledgment closed
   **Then** tests that fail before the change cover 1 and 2, and the docs describe both

## References

- src/plotroom/core/next_items.py
- src/plotroom/adapters/mcp/server.py
- related: #413, #396
- found in a trial on 0.5.2, 2026-12-06

## Notes

- Decision: 2026-12-06, filed on mgd43b's go-ahead: "File all five".
