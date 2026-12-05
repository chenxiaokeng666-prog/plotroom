---
id: 41
type: story
title: "A one-shot command reads the merge gate for a pull request"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
tracker_id: "409"
remote: "https://github.com/mgd43b/plotroom/issues/409"
tracker_status: backlog
---

# A one-shot command reads the merge gate for a pull request

## Description

A consumer's merge script cannot read Plotroom's merge gate: `merge_gate` is an MCP tool (`src/plotroom/adapters/mcp/server.py`, `Ledger.merge_gate` in `src/plotroom/core/ledger.py`), and the command line (`src/plotroom/app/cli.py`: serve, connect, import, watch, bridge, token) has no one-shot read. In a trial on 0.4.4 the gate's advice went unused for a whole sprint. The consumer's orchestrator wants its merge script to read the gate for the same head and print whether they agree, without acting on it.

Asked by a consumer's orchestrator in a trial on 0.4.4, 2026-12-05.

## Acceptance Criteria

1. **One command reads the gate**
   **Given** a running daemon and a clerk or orchestrator token
   **When** `plotroom gate <pr> --head <sha>` (or the chosen name) is run
   **Then** it prints the verdict and its reasons as JSON, pinned to that head, and exits
2. **Exit status is scriptable**
   **Given** the same command
   **When** the verdict is MERGE, not MERGE, or the call fails
   **Then** the exit status tells the three apart, and the docs list the codes
3. **Roles are enforced**
   **Given** a token whose role may not read the gate
   **When** the command is run
   **Then** it is refused, as the MCP tool refuses
4. **Tests and docs**
   **Given** the test suite and the CLI docs
   **When** a reader looks up the command
   **Then** tests that fail before the change cover 1 to 3, and the docs show a merge script using it

## References

- src/plotroom/app/cli.py
- src/plotroom/core/ledger.py
- src/plotroom/adapters/mcp/server.py
- related: #110, #405
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
- #405 (PR #406) is changing `Ledger.merge_gate` at the same time; build on main after it merges or merge it in.
