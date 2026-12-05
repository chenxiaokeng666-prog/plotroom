---
id: 37
type: story
title: "Checklist steps have stable ids, and a missing step names the steps that exist"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
tracker_id: "410"
remote: "https://github.com/mgd43b/plotroom/issues/410"
tracker_status: backlog
---

# Checklist steps have stable ids, and a missing step names the steps that exist

## Description

`checklist_done` finds a step by its exact text (`complete_checklist_step` in `src/plotroom/core/checklists.py`). When a lane declares its checklist again with new wording, a close by the old text fails with a bare "checklist step not found". This happened twice to a consumer's orchestrator in a trial on 0.4.4, 2026-12-05.

## Acceptance Criteria

1. **A step can be closed by a stable reference**
   **Given** an active checklist
   **When** a step is closed by its id or index, as `lane`/`snapshot` list it
   **Then** that step closes, whatever its wording
2. **Text still works**
   **Given** an active checklist
   **When** a step is closed by its exact text
   **Then** it closes, as today
3. **A miss lists the steps**
   **Given** a close that names no existing step
   **When** `checklist_done` is called
   **Then** the error lists the checklist's open steps with their ids and text
4. **Tests and docs**
   **Given** the test suite and the checklist docs
   **When** a reader looks up how to close a step
   **Then** tests that fail before the change cover 1 to 3, and the docs show closing by id

## References

- src/plotroom/core/checklists.py
- src/plotroom/core/lanes.py
- src/plotroom/adapters/mcp/server.py
- asked in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
